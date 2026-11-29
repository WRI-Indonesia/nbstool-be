# application/apis/document_apis/monitoring/routes.py
from flask import jsonify, request, make_response, g as g_var
from .. import document_apis_blueprint
from .... import db

from flask_cors import cross_origin

import os
import uuid

from ....utils.common import AppMessageException
from ....utils.common import app_exception_handler, success_handler

from ....utils.document_generator.v3 import generate_monitoring_v3, wildlife_catalog
from ....utils.document_generator.v3.context import wildlife_actions
from ....utils.geos.v3.common import load_activity_table, load_longform_table, norm_activity
from ....utils.geos.v3.config import ACTIVITY_TABLE, LONGFORM_TABLE, PATHWAY_ECOSYSTEM_CODES
from ....models.geos_models.models import DataAnalyzer
from ....models.master_models.models import DocumentList
from ..utils import generate_extra_tags, load_draft, save_draft

from .. import gcs

# Monitoring layers on top of feasibility: the socio-economic answers are collected once in the
# feasibility form, so the monitoring draft and render read them underneath monitoring's own.
_BASE_TYPES = ('FeasibilityV3',)


# v3: F03 monitoring plan, same single-endpoint flow as /feasibility/v3. GET returns the form
# draft (monitoring answers over feasibility answers over analyser prefill). POST always SAVES
# the payload's form/user_input into the MonitoringV3 draft (atomic key-level merge, see
# utils.save_draft), and with `generate: true` also renders the docx.
#
# Body: { "session_id": str, "form": {...}, "user_input": {"<tag text>": "value"},
#         "generate": bool (default false) }
@document_apis_blueprint.route('/monitoring/v3', methods=['GET'])
@cross_origin()
def documents_monitoring_v3_get():
    g_var.__api_name__ = 'documents_monitoring_v3_get'

    try:
        session_id = request.args.get('session_id')
        if not session_id:
            raise AppMessageException('please provide session_id')

        analyzer, form, user_input = load_draft(session_id, 'MonitoringV3', _BASE_TYPES)

        # Read-only seed for the F05 plan builder: the user's pathway-screen selections and the
        # selected activity rows from the benefit run, plus the pathway cards themselves. Never merged into the
        # stored draft -- a seeded `mpPlan` would be clobbered wholesale by the first save,
        # and stored answers must keep winning.
        benefit = (getattr(analyzer, 'benefit_json', None) if analyzer else None) or {}
        general = benefit.get('general_benefit') or {}

        # Indicator rows live in /monitoring/v3/activities (static, HTTP-cached); this seed
        # stays per-session and slim: the frontend joins the two by activity_id.
        # The pathway screen's own cards (ecosystem -> intervention -> activities, its order and
        # dedup), so step 1 can list exactly what the user saw there. Legacy v2 rows store a list
        # in this column and have no cards.
        pathway = (getattr(analyzer, 'intervention_eligibility_json', None) if analyzer else None)
        cards = (pathway.get('ecosystems') or []) if isinstance(pathway, dict) else []

        selections = (benefit.get('assumptions') or {}).get('selections') or {}
        plan_seed = {
            'selections': selections,
            # The site's wildlife conservation actions (4.4) with the pathway-screen picks
            # marked; join to the catalogue's `wildlife_activities` by `code` for indicators.
            'wildlife_activities': wildlife_actions(pathway, selections),
            'activities': general.get('activities') or [],
            'ecosystems': [{
                'ecosystem': card.get('ecosystem'),
                'key': str(card.get('label') or '').lower(),
                'label': card.get('label'),
                'interventions': [{
                    'intervention': i.get('intervention'),
                    'activities': [{'activity_id': a.get('activity_id'), 'activity': a.get('activity'),
                                    'ecosystem_label': a.get('ecosystem_label')}
                                   for a in i.get('activities') or []],
                } for i in card.get('interventions') or []],
            } for card in cards if isinstance(card, dict)],
        }

        results = {'form': form, 'user_input': user_input, 'plan_seed': plan_seed}
        return make_response(jsonify(success_handler({'result': results})), 200)
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error


# The full monitoring-indicator catalogue: the 31 longform activities, one item per catalog
# activity_id, each with its ecosystem, pathway and indicator rows from the activities-longform
# matrix. Session-independent, so it is served with
# a day of HTTP cache -- browsers and the CDN reuse it across sessions instead of every
# /monitoring/v3 GET carrying ~40 indicator rows per activity. The frontend joins it to
# plan_seed.activities by activity_id (ids come from the canonical catalog; the longform
# activities newer than that catalog have activity_id null and cannot appear in an AOI's
# activity list anyway).
@document_apis_blueprint.route('/monitoring/v3/activities', methods=['GET'])
@cross_origin()
def documents_monitoring_v3_activities():
    g_var.__api_name__ = 'documents_monitoring_v3_activities'

    try:
        longform = load_longform_table(LONGFORM_TABLE)
        # One text can carry several ids (one per catalog ecosystem, e.g. Dryland 11 / Savanna
        # 14), and plan_seed carries whichever the AOI hit -- so emit one item per id.
        ids = {}
        for (_, ec), rows in load_activity_table(ACTIVITY_TABLE).items():
            for row in rows:
                ids.setdefault(norm_activity(row['activity']), {}).setdefault(
                    row['activity_id'], PATHWAY_ECOSYSTEM_CODES.get(ec))

        items = [{
            'activity_id': activity_id,
            'activity': slot['activity'],
            'ecosystem': slot['ecosystem'],
            'ecosystem_label': label,
            'pathway': slot['pathway'],
            'indicators': list(slot['indicators']),
        } for key, slot in longform.items()
          for activity_id, label in (ids.get(key) or {None: None}).items()]
        items.sort(key=lambda i: (i['ecosystem'], i['pathway'], i['activity']))

        # The wildlife conservation activities, one item per IUCN action code. Empty when the
        # catalogue file is not published -- never a failure of the main catalogue.
        wildlife = [dict(slot, indicators=list(slot['indicators']))
                    for _, slot in sorted(wildlife_catalog().items())]

        response = make_response(jsonify(success_handler({'result': {
            'activities': items, 'wildlife_activities': wildlife}})), 200)
        response.headers['Cache-Control'] = 'public, max-age=86400'
        return response
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error


@document_apis_blueprint.route('/monitoring/v3', methods=['POST'])
@cross_origin()
def documents_monitoring_v3():
    g_var.__api_name__ = 'documents_monitoring_v3'

    g_var.__log_it__ = True
    g_var.__session_id__ = None
    g_var.__description_data__ = {}
    try:
        g_var.__request_data__ = request.get_json()
    except:
        pass

    try:
        if not request.is_json:
            raise AppMessageException('please provide json data')

        data = request.get_json()
        session_id = data.get('session_id')
        if not session_id:
            raise AppMessageException('please provide session_id')
        g_var.__session_id__ = session_id

        # Save first, always: the draft is never stale after a POST, whether or not it generates.
        save_draft(session_id, 'MonitoringV3',
                   data.get('form') or {}, data.get('user_input') or {})

        if not data.get('generate'):
            db.session.commit()
            return make_response(jsonify(success_handler({'result': {'message': 'saved'}})), 200)

        analyzer, form, user_input = load_draft(session_id, 'MonitoringV3', _BASE_TYPES)
        if not analyzer:
            raise AppMessageException('fail, session id Not found')

        output_path = generate_monitoring_v3(session_id, analyzer, form=form,
                                             user_input=user_input,
                                             extra_tags=generate_extra_tags(session_id))

        gcs.upload(output_path)

        document = DocumentList()
        document.project_id = session_id
        document.document_id = str(uuid.uuid4())
        document.document_type = 'MonitoringV3'
        document.document_status = 'Final'
        document.document_name = os.path.basename(output_path)
        document.client_name = 'Monitoring Plan'
        db.session.add(document)
        db.session.commit()

        return make_response(jsonify(success_handler({'result': {
            'message': 'generated',
            'document_id': document.document_id,
            'document_name': document.document_name,
        }})), 200)
    except AppMessageException as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 400) # send bad request
    except Exception as e:
        return make_response(jsonify(app_exception_handler(e, services=g_var.__api_name__)), 500) # send internal error
