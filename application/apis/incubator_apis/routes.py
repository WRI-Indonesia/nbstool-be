# application/apis/incubator_apis/routes.py
from flask import jsonify, request, make_response, current_app, g as g_var, send_file
from flask_login import current_user
from . import incubator_apis_blueprint
from ... import db
from ...models.master_models.models import DocumentList, DocumentData, Organization, Settings
from ...models.user_models.models import UserSessions

from datetime import datetime, timedelta
from flask_cors import cross_origin
from werkzeug.utils import secure_filename

import os
import gc
import uuid
import json
import base64

from ...utils.common import AppMessageException, get_date, set_attr, get_default_list_param
from ...utils.common import app_exception_handler, success_handler
from ...utils.common.mail import BaseMail, EMailIncubatorsReviewToIncubator, EMailIncubatorsReviewToUser

from ...utils.cloud_gdrive import CloudDrive
from ...utils.cloud_storage import CloudStorage
from ...utils.cloud_pubsub import CloudPubSub

drive = CloudDrive()
gcs = CloudStorage()
pubsub = CloudPubSub()

# "Are carbon rights secured to the land for more than 25 years?" (fe-v2 send-incubator-modal values)
CARBON_RIGHTS = ('secured', 'not_secured', 'in_process')

REVIEW_PROCESSING_WINDOW = timedelta(minutes=30)  # a review takes minutes; older requests with no outcome were lost


def incubator_review_statuses(session_ids):
    """`{session_id: {'status', 'requested_at'}}` from the request and worker-outcome log rows, one
    query for any number of projects. status: None (can submit), 'processing' (requested, no outcome
    yet), 'submitted' (the worker sent it), 'failed' (the last review failed; can submit again)."""
    rows = db.session.execute(db.text('''
        select session_id,
            bool_or(activity_type_code = 'post_incubator_review_task' and log_type_code = 'LOG_SUCCESS') as sent,
            max(created_at) filter (where activity_type_code = 'post_incubator_review' and log_type_code = 'LOG_SUCCESS') as requested_at,
            max(created_at) filter (where activity_type_code = 'post_incubator_review_task') as outcome_at
        from tbl_logger_logs
        where session_id = any(:session_ids) and activity_type_code in ('post_incubator_review', 'post_incubator_review_task')
        group by session_id
    '''), {'session_ids': list(session_ids)}).all()
    statuses = {session_id: {'status': None, 'requested_at': None} for session_id in session_ids}
    now = get_date()
    for row in rows:
        pending = row.requested_at and (not row.outcome_at or row.requested_at > row.outcome_at)
        if row.sent:
            status = 'submitted'
        elif pending and now - row.requested_at < REVIEW_PROCESSING_WINDOW:
            status = 'processing'
        elif row.outcome_at:
            status = 'failed'
        else:
            status = None  # only requests that never got an outcome: lost or from the old v2 flow
        statuses[row.session_id] = {'status': status,
                                    'requested_at': row.requested_at.isoformat() if status and row.requested_at else None}
    return statuses


@incubator_apis_blueprint.route('/review', methods=['POST'])
@cross_origin()
def post_incubator_review():
    g_var.__api_name__ = 'post_incubator_review'

    g_var.__log_it__ = True
    g_var.__session_id__ = None
    g_var.__description_data__ = {}
    try:
        g_var.__request_data__ = request.get_json()
    except:
        pass

    try:
        if not current_user.is_authenticated:
            return make_response(jsonify(app_exception_handler('not logged in', 401)), 401)

        if not request.is_json:
            raise AppMessageException('please provide json data')
        
        data = request.get_json()

        document_id = data.get('document_id')

        if not document_id:
            raise AppMessageException('please provide document id')

        carbon_rights = data.get('carbon_rights')
        if carbon_rights not in CARBON_RIGHTS:
            raise AppMessageException('please provide carbon_rights: {}'.format(', '.join(CARBON_RIGHTS)))

        known_document = DocumentList.query.filter_by(document_id=document_id).first()
        if not known_document:
            raise AppMessageException('invalid document id: document not found')
        
        user_sessions = UserSessions.query.filter_by(session_id=known_document.project_id).first()
        if not user_sessions:
            raise AppMessageException('sorry, you dont have permission to submit this document for incubators (1)')
        if user_sessions.user_id != current_user.id:
            raise AppMessageException('sorry, you dont have permission to submit this document for incubators (2)')
        
        g_var.__session_id__ = known_document.project_id

        # one review per project; a failed one may be submitted again
        status = incubator_review_statuses([known_document.project_id])[known_document.project_id]['status']
        if status == 'submitted':
            raise AppMessageException('this project has already been submitted for incubator review')
        if status == 'processing':
            raise AppMessageException('this project is being submitted for incubator review, please check your email in a few minutes')

        # the v3 incubator worker (jobs/incubator_worker.py on main) builds the v3 feasibility docx,
        # uploads it to Drive and sends both emails; this route only queues the request
        INCUBATOR_PUBSUB_TOPIC = Settings.find_by_name(name='INCUBATOR_PUBSUB_TOPIC')
        try:
            INCUBATOR_PUBSUB_TOPIC = INCUBATOR_PUBSUB_TOPIC.value
        except Exception as e:
            current_app.logger.info('incubator review: {}'.format(str(e)))
            raise Exception('incubator review: incubator pubsub topic invalid or not found')

        message = {
            'session_id': known_document.project_id,
            'document_id': document_id,
            'carbon_rights': carbon_rights,
            'requested_at': get_date().isoformat(),
        }
        message_id = pubsub.publish(INCUBATOR_PUBSUB_TOPIC, message, event='incubator_review', session_id=known_document.project_id)

        # off: v2 flow (Drive upload of the v2 docx + emails), replaced by the v3 worker above
        # off: organization_type = Organization.query.filter_by(id=current_user.organization_type_id).first()
        # off: user = current_user.to_json()
        # off:
        # off: if current_user.extended_data:
        # off:     user.update(current_user.extended_data)
        # off:
        # off: # prepare incubators email
        # off: INCUBATOR_EMAIL_LIST = Settings.find_by_name(name='INCUBATOR_EMAIL_LIST')
        # off: try:
        # off:     INCUBATOR_EMAIL_LIST = INCUBATOR_EMAIL_LIST.value
        # off: except Exception as e:
        # off:     current_app.logger.info('incubator review: {}'.format(str(e)))
        # off:     raise Exception('incubator review: incubator email list invalid or not found')
        # off: # end prepare incubators email
        # off: 
        # off: # download document from gcs
        # off: filename = known_document.document_name
        # off: if known_document.document_type == 'CCB':
        # off:     filepath = 'generated-file/docx-ccb/{}'.format(filename)
        # off: else:
        # off:     filepath = 'generated-file/docx/{}'.format(filename)
        # off: gcs.download(filepath)
        # off: # end download document from gcs
        # off: 
        # off: # upload document to drive
        # off: INCUBATOR_DRIVE_ID = Settings.find_by_name(name='INCUBATOR_DRIVE_ID')
        # off: try:
        # off:     INCUBATOR_DRIVE_ID = INCUBATOR_DRIVE_ID.value
        # off: except Exception as e:
        # off:     current_app.logger.info('incubator review: {}'.format(str(e)))
        # off:     raise Exception('incubator review: incubator drive id invalid or not found')
        # off: folder = drive.create_anyone_folder('[{}] {} Document\'s'.format(str(get_date().timestamp()).split('.')[0], user.get('organization_name')), INCUBATOR_DRIVE_ID)
        # off: file_id = drive.create_document(
        # off:     path=filepath,
        # off:     name=known_document.client_name,
        # off:     parents_id=folder.get('id')
        # off: )
        # off: # end upload document to drive
        # off: 
        # off: # prepare mail
        # off: mail_ = BaseMail(
        # off:     to=INCUBATOR_EMAIL_LIST,
        # off:     subject=EMailIncubatorsReviewToIncubator.SUBJECT,
        # off:     template=EMailIncubatorsReviewToIncubator.TEMPLATE,
        # off:     data={
        # off:         'user': current_user.to_json(),
        # off:         'document_link': folder.get('webViewLink'),
        # off:         'organization_type': organization_type.to_json(),
        # off:     }
        # off: )
        # off: mail_.send_brevo_mail() # send to incubator
        # off:
        # off: mail_.to = current_user.email
        # off: mail_.subject = EMailIncubatorsReviewToUser.SUBJECT
        # off: mail_.template = EMailIncubatorsReviewToUser.TEMPLATE
        # off: mail_.send_brevo_mail() # send to user
        # off: # end prepare mail
        # off:

        results = { 'message_id': message_id }

        return make_response(jsonify(success_handler({ 'result': results })), 200)
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error

@incubator_apis_blueprint.route('/review/v3', methods=['POST'])
@cross_origin()
def post_incubator_review_v3():
    g_var.__api_name__ = 'post_incubator_review_v3'

    g_var.__log_it__ = True
    g_var.__session_id__ = None
    g_var.__description_data__ = {}
    try:
        g_var.__request_data__ = request.get_json()
    except:
        pass

    try:
        if not current_user.is_authenticated:
            return make_response(jsonify(app_exception_handler('not logged in', 401)), 401)

        if not request.is_json:
            raise AppMessageException('please provide json data')
        
        data = request.get_json()

        session_id = data.get('session_id')

        if not session_id:
            raise AppMessageException('please provide session id')
        
        user_sessions = UserSessions.find_by_session_id(session_id)
        if not user_sessions:
            raise AppMessageException('sorry, you dont have permission to submit this project for incubators (1)')
        if user_sessions.user_id != current_user.id:
            raise AppMessageException('sorry, you dont have permission to submit this project for incubators (2)')
        
        g_var.__session_id__ = session_id
        
        organization_type = Organization.query.filter_by(id=current_user.organization_type_id).first()
        user = current_user.to_json()

        if current_user.extended_data:
            user.update(current_user.extended_data)

        # prepare incubators email
        INCUBATOR_EMAIL_LIST = Settings.find_by_name(name='INCUBATOR_EMAIL_LIST')
        try:
            INCUBATOR_EMAIL_LIST = INCUBATOR_EMAIL_LIST.value
        except Exception as e:
            current_app.logger.info('incubator review v3: {}'.format(str(e)))
            raise Exception('incubator review v3: incubator email list invalid or not found')
        # end prepare incubators email

        # prepare pubsub topic
        INCUBATOR_PUBSUB_TOPIC = Settings.find_by_name(name='INCUBATOR_PUBSUB_TOPIC')
        try:
            INCUBATOR_PUBSUB_TOPIC = INCUBATOR_PUBSUB_TOPIC.value
        except Exception as e:
            current_app.logger.info('incubator review v3: {}'.format(str(e)))
            raise Exception('incubator review v3: incubator pubsub topic invalid or not found')
        # end prepare pubsub topic

        # publish review request
        message = {
            'session_id': session_id,
            'project_name': user_sessions.project_name,
            'user': user,
            'organization_type': organization_type.to_json() if organization_type else None,
            'incubator_email_list': INCUBATOR_EMAIL_LIST,
            'requested_at': get_date().isoformat(),
        }
        message_id = pubsub.publish(INCUBATOR_PUBSUB_TOPIC, message, event='incubator_review', session_id=session_id)
        # end publish review request

        results = { 'message_id': message_id }

        return make_response(jsonify(success_handler({ 'result': results })), 200)
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error
