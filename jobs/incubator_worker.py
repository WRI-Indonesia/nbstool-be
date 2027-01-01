#!/usr/bin/python3

'''
incubator review worker for v2 projects.

fe-v2's "Send for review" (production-legacy POST /incubators/review) publishes
{session_id, document_id, requested_at} to INCUBATOR_PUBSUB_TOPIC. For each message this worker:
runs the full v3 analysis + benefit in memory, writes a v3 feasibility docx, uploads it to a new
Drive folder, mails the incubators (10-item body) and the submitter, then acks.

Nothing is saved to the project: a v3 save stamps analyzer_version='v3', which hides the project
from fe-v2's list and overwrites its v2 *_json columns. The outcome is one tbl_logger_logs row
(activity post_incubator_review_task, LOG_SUCCESS / LOG_FAILED with error_detail).

run from the repo root, with the app's env (DB, GIS, GCS, Drive key, MAIL_SMTP_*) plus:
    INCUBATOR_SUBSCRIPTION=projects/<project>/subscriptions/<name>
    python jobs/incubator_worker.py
'''

__jobs_name__ = 'incubator_worker'

import os
import sys
import glob
import json
import logging
from types import SimpleNamespace
from datetime import datetime, UTC

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root

from flask import g
from google.api_core.exceptions import DeadlineExceeded
from google.cloud import pubsub_v1
from sqlalchemy.orm import scoped_session, sessionmaker

from run import app
from application import db
from application.models.user_models.models import User, UserSessions
from application.models.geos_models.models import MapExplorer
from application.models.master_models.models import Organization, Settings
from application.utils.common import get_date
from application.utils.common.mail import BaseMail, EMailIncubatorsReviewToIncubator, EMailIncubatorsReviewToUser
from application.utils.logger import log_func
from application.utils.document_generator.v3 import generate_feasibility_v3
from application.utils.document_generator.v3.prefill import feasibility_prefill, merge_form
from application.utils.geos.v3.common import prepare_aoi_from_session
from application.utils.geos.v3.run_analysis import stream_analysis
from application.utils.geos.v3.benefit.run_benefit import stream_benefit
from application.apis.document_apis.utils import generate_extra_tags
from application.apis.geo_apis.feature.persist import ANALYSIS_COLUMNS, _merge
from application.apis.incubator_apis.routes import _review_facts, drive

SUBSCRIPTION = os.environ.get('INCUBATOR_SUBSCRIPTION')
# email item 10, from the submitter's answer (legacy /incubators/review carbon_rights)
CARBON_RIGHTS = {'secured': 'Secured', 'not_secured': 'Not secured', 'in_process': 'In the process of securing'}
ANALYZER_COLUMNS = ('site_information_json', 'nature_json', 'climate_json', 'people_json',
                    'threat_json', 'intervention_eligibility_json', 'benefit_json')


def print_log(s):
    print('[{} UTC] {} - {}'.format(datetime.now(UTC).isoformat(), __jobs_name__, s), file=sys.stdout)
    sys.stdout.flush()


def collect_ndjson(lines, spec_for) -> dict:
    """`{column: value}` from a whole NDJSON stream, merged the way persist_ndjson stores it,
    without saving. Heartbeat (blank) and preparation/end lines are skipped. A component that
    crashed (error_status state 'partial') or a stream without its 'end' line raises: a gutted
    analysis must not reach the incubators as a finished document. State 'failed' is a final
    answer (e.g. no data for the area) and passes."""
    updates, ended = {}, False
    for line in lines:
        if not line.strip():
            continue
        payload = json.loads(line)
        process, data = payload['process'], payload['data']
        if (payload.get('error_status') or {}).get('state') == 'partial':
            raise Exception('analysis component crashed: {}'.format(process))
        ended = ended or process == 'end'
        spec = spec_for(process) if data and process not in ('preparation', 'end') else None
        if spec:
            column, nested = spec
            updates[column] = _merge(updates.get(column), {process: data} if nested else data)
    if not ended:
        raise Exception('analysis stream ended early')
    return updates


def all_eligible(pathway):
    """Pathway-screen selections for a project that never made any (a v2 project): every pathway
    with eligible area, all of its activities (empty list = all), every wildlife action."""
    selections = {}
    for card in pathway.get('ecosystems') or []:
        on = {(i.get('intervention') or '').lower(): True for i in card.get('interventions') or []
              if i.get('eligible') and (i.get('area_ha') or 0) > 0}
        if on:
            selections[(card.get('label') or '').lower()] = {**on, 'activities': []}
    codes = [str(a.get('code')) for a in (pathway.get('conservation_actions') or {}).get('actions') or []]
    if codes:
        selections['wildlife'] = {'activities': codes}
    return selections


def analyse_in_memory(session_id):
    """Full v3 analysis + benefit for a session, never saved. Returns a DataAnalyzer-shaped object."""
    aoi = prepare_aoi_from_session(session_id)
    columns = collect_ndjson(stream_analysis(aoi, None, lambda process: None), ANALYSIS_COLUMNS.get)
    site = columns.get('site_information_json') or {}
    explorer = MapExplorer.find_by_session_id(session_id)
    duration = (explorer.project_duration if explorer else None) or 30
    benefit = stream_benefit(aoi, duration, site.get('historical_deforestation_percentage'), True,
                             selections=all_eligible(columns.get('intervention_eligibility_json') or {}))
    columns.update(collect_ndjson(benefit, lambda process: ('benefit_json', True)))
    return SimpleNamespace(**{column: columns.get(column) for column in ANALYZER_COLUMNS})


def send_review(user, filepath, document_name, project):
    """Upload the document into a new Drive folder, then mail the incubators and the submitter."""
    organization_type = Organization.query.filter_by(id=user.organization_type_id).first()
    user_json = user.to_json()
    if user.extended_data:
        user_json.update(user.extended_data)

    email_list = Settings.find_by_name(name='INCUBATOR_EMAIL_LIST')
    drive_id = Settings.find_by_name(name='INCUBATOR_DRIVE_ID')
    if not email_list or not email_list.value or not drive_id or not drive_id.value:
        raise Exception('incubator review: INCUBATOR_EMAIL_LIST or INCUBATOR_DRIVE_ID setting not found')

    folder = drive.create_anyone_folder('[{}] {} Document\'s'.format(
        str(get_date().timestamp()).split('.')[0], user_json.get('organization_name')), drive_id.value)
    drive.create_document(path=filepath, name=document_name, parents_id=folder.get('id'))

    mail_ = BaseMail(
        to=email_list.value,
        subject=EMailIncubatorsReviewToIncubator.SUBJECT,
        template=EMailIncubatorsReviewToIncubator.TEMPLATE,
        data={
            'user': user.to_json(),
            'document_link': folder.get('webViewLink'),
            'organization_type': organization_type.to_json() if organization_type else {},
            'project': project,
        }
    )
    if not mail_.send_brevo_mail():  # send to incubator
        raise Exception('incubator review: incubator email failed')

    mail_.to = user.email
    mail_.subject = EMailIncubatorsReviewToUser.SUBJECT
    mail_.template = EMailIncubatorsReviewToUser.TEMPLATE
    mail_.send_brevo_mail()  # send to user: the incubators already have it, so no raise


def review(session_id, request_data):
    """Analyse, write the feasibility document, send. Logs one tbl_logger_logs row."""
    g.__api_name__ = 'post_incubator_review_task'
    g.__session_id__ = session_id
    g.__request_data__ = request_data
    g.__description_data__ = {}
    result = {'status_code': 200, 'json_response': True}
    path = None
    try:
        project_row = UserSessions.find_by_session_id(session_id)
        if not project_row or not project_row.user_id:
            raise Exception('invalid session id: project not found')
        user = db.session.get(User, project_row.user_id)

        analyzer = analyse_in_memory(session_id)
        project = {'name': project_row.project_name or '-', **_review_facts(analyzer, session_id),
                   'carbon_rights': CARBON_RIGHTS.get(request_data.get('carbon_rights'), '-')}
        tags = generate_extra_tags(session_id)
        if user.organization_name:  # generate_extra_tags reads current_user, absent here
            tags['Name of Organisation or Entity'] = user.organization_name
        path = generate_feasibility_v3(session_id, analyzer, merge_form({}, feasibility_prefill(analyzer)),
                                       {}, tags)
        send_review(user, path, 'Feasibility Study', project)
        g.log_type_code = 'LOG_SUCCESS'
        result['data'] = {'message': 'review sent'}
        print_log('review sent: {}'.format(session_id))
    except Exception as e:
        db.session.rollback()
        logging.exception('incubator review for %s', session_id)
        g.log_type_code = 'LOG_FAILED'
        result.update(status_code=500, data={'message': 'review failed'}, error_detail=str(e)[:4000])
        print_log('review FAILED: {}: {}'.format(session_id, e))
    finally:
        # by pattern, not from `path`: a failed render leaves the figures behind with path unset
        for leftover in glob.glob(os.path.join('generated-file', 'docx-v3', session_id + '-*')) + \
                glob.glob(os.path.join('generated-file', 'boundary-map', session_id + '.png')):
            os.remove(leftover)
        session = scoped_session(sessionmaker(autocommit=False, bind=db.engine))
        log_func(session, result)
        session.remove()


def handle(message):
    try:
        data = json.loads(message.data)
        session_id = data.get('session_id') if isinstance(data, dict) else None
    except ValueError:
        session_id = None
    if not session_id:
        print_log('dropped message {}: no session_id'.format(message.message_id))
        return
    with app.test_request_context():
        # one review per project (the legacy route checks too, but two quick clicks can both pass it)
        if db.session.execute(db.text(
                "select 1 from tbl_logger_logs where session_id = :session_id and log_type_code = 'LOG_SUCCESS'"
                " and activity_type_code = 'post_incubator_review_task' limit 1"), {'session_id': session_id}).first():
            print_log('review skipped, already sent: {} (message {})'.format(session_id, message.message_id))
            return
        print_log('review started: {} (message {})'.format(session_id, message.message_id))
        review(session_id, {'session_id': session_id, 'document_id': data.get('document_id'),
                            'carbon_rights': data.get('carbon_rights'), 'requested_at': data.get('requested_at'), 'message_id': message.message_id})


if __name__ == '__main__':
    if not SUBSCRIPTION:
        print_log('please provide INCUBATOR_SUBSCRIPTION (projects/<project>/subscriptions/<name>)')
        sys.exit(1)
    subscriber = pubsub_v1.SubscriberClient()
    print_log('listening on {}'.format(SUBSCRIPTION))
    # One message at a time, ACKED BEFORE the run (at most once): a run that OOMs or crashes the
    # process cannot come back as a poison message that re-runs a 2 GB analysis for 7 days, or
    # mail the incubators twice. A failed run is logged LOG_FAILED; the user submits again.
    # shortcut: a container killed mid-run loses that review silently (only 'review started' in
    # the docker log); add a dead-letter topic + ack-after if lost reviews ever matter.
    while True:
        try:
            response = subscriber.pull(request={'subscription': SUBSCRIPTION, 'max_messages': 1}, timeout=60)
        except DeadlineExceeded:
            continue  # nothing queued
        for received in response.received_messages:
            subscriber.acknowledge(request={'subscription': SUBSCRIPTION, 'ack_ids': [received.ack_id]})
            try:
                handle(received.message)
            except Exception as e:  # never let one review stop the loop
                logging.exception('incubator worker')
                print_log('handler error: {}'.format(e))
