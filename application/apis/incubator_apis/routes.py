# application/apis/incubator_apis/routes.py
from flask import jsonify, request, make_response, current_app, g as g_var, send_file
from flask_login import current_user
from . import incubator_apis_blueprint
from ... import db
from ...models.master_models.models import DocumentList, DocumentData, Organization, Settings
from ...models.user_models.models import UserSessions
from ...models.geos_models.models import DataAnalyzer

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
from ...utils.document_generator.v3.context import _join, _sentences, wildlife_actions
from ..project_apis.routes import _pathway_json, _project_area_ha, _project_ecosystems

drive = CloudDrive()
gcs = CloudStorage()


def _review_facts(analyzer, session_id):
    """The analysis lines of the incubator email, as display text ('-' = not known yet)."""
    site = (analyzer.site_information_json if analyzer else None) or {}
    benefit = (analyzer.benefit_json if analyzer else None) or {}
    selections = (benefit.get('assumptions') or {}).get('selections') or {}
    pathway = _pathway_json(analyzer)

    # Toggled pathways only; an empty id list means all of them (as in the feasibility document).
    activities = []
    for card in pathway.get('ecosystems') or []:
        chosen = selections.get((card.get('label') or '').lower()) or {}
        ids = {str(i) for i in chosen.get('activities') or []}
        for intervention in card.get('interventions') or []:
            if chosen.get((intervention.get('intervention') or '').lower()):
                activities += [a.get('activity') for a in intervention.get('activities') or []
                               if not ids or str(a.get('activity_id')) in ids]
    activities += [a['conservation_activity'] or a['conservation_action']
                   for a in wildlife_actions(pathway, selections) if a['selected']]

    area = _project_area_ha(analyzer, session_id)
    net = benefit.get('net_errs') or {}
    net_errs = crediting = 'Not applicable' if net.get('applicable') is False else None
    if net.get('net_tco2e') is not None:
        years = net['duration_years']
        net_errs = (f"{net['net_tco2e']:,.0f} tCO2e over {years} years "
                    f"({net['annual_mean_tco2e']:,.0f} tCO2e per year)")
        crediting = f"{'Yes' if years > 25 else 'No'} ({years} years)"

    return {key: value or '-' for key, value in {
        'location': _join([site.get('district'), site.get('province'), site.get('country')]),
        'ecosystems': _join(e['name'] for e in _project_ecosystems(analyzer)),
        'area': f'{area:,.2f} ha' if area is not None else None,
        'activities': _sentences(activities),
        'net_errs': net_errs,
        'crediting': crediting,
    }.items()}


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

        project_id = data.get('project_id')

        if not project_id:
            raise AppMessageException('please provide project id')

        user_sessions = UserSessions.find_by_session_id(project_id)
        if not user_sessions:
            raise AppMessageException('invalid project id: project not found')
        if user_sessions.user_id != current_user.id:
            raise AppMessageException('sorry, you dont have permission to submit this project for incubators')

        g_var.__session_id__ = project_id

        # newest first
        documents = DocumentList.find_by_project_id_and_document_type(project_id, 'FeasibilityV3', 'all')
        if not documents:
            raise AppMessageException('please generate the feasibility document first')
        known_document = documents[0]

        organization_type = Organization.query.filter_by(id=current_user.organization_type_id).first()
        user = current_user.to_json()

        if current_user.extended_data:
            user.update(current_user.extended_data)

        # prepare incubators email
        INCUBATOR_EMAIL_LIST = Settings.find_by_name(name='INCUBATOR_EMAIL_LIST')
        try:
            INCUBATOR_EMAIL_LIST = INCUBATOR_EMAIL_LIST.value
        except Exception as e:
            current_app.logger.info('incubator review: {}'.format(str(e)))
            raise Exception('incubator review: incubator email list invalid or not found')
        # end prepare incubators email
        
        project = {'name': user_sessions.project_name or '-',
                   **_review_facts(DataAnalyzer.find_by_session_id(project_id), project_id)}

        # download document from gcs
        filepath = 'generated-file/docx-v3/{}'.format(known_document.document_name)
        gcs.download(filepath)
        if not os.path.exists(filepath) or os.path.getsize(filepath) == 0:
            raise AppMessageException('we are still generating your file, please wait a minute')
        # end download document from gcs
        
        # upload document to drive
        INCUBATOR_DRIVE_ID = Settings.find_by_name(name='INCUBATOR_DRIVE_ID')
        try:
            INCUBATOR_DRIVE_ID = INCUBATOR_DRIVE_ID.value
        except Exception as e:
            current_app.logger.info('incubator review: {}'.format(str(e)))
            raise Exception('incubator review: incubator drive id invalid or not found')
        folder = drive.create_anyone_folder('[{}] {} Document\'s'.format(str(get_date().timestamp()).split('.')[0], user.get('organization_name')), INCUBATOR_DRIVE_ID)
        file_id = drive.create_document(
            path=filepath,
            name=known_document.client_name,
            parents_id=folder.get('id')
        )
        # end upload document to drive
        
        # prepare mail
        mail_ = BaseMail(
            to=INCUBATOR_EMAIL_LIST,
            subject=EMailIncubatorsReviewToIncubator.SUBJECT,
            template=EMailIncubatorsReviewToIncubator.TEMPLATE,
            data={
                'user': current_user.to_json(),
                'document_link': folder.get('webViewLink'),
                'organization_type': organization_type.to_json(),
                'project': project,
            }
        )
        mail_.send_brevo_mail() # send to incubator

        mail_.to = current_user.email
        mail_.subject = EMailIncubatorsReviewToUser.SUBJECT
        mail_.template = EMailIncubatorsReviewToUser.TEMPLATE
        mail_.send_brevo_mail() # send to user
        # end prepare mail

        results = { }

        return make_response(jsonify(success_handler({ 'result': results })), 200)
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error
