"""Exclusive WhatsApp/CRM consumer sharing the established local content engine.

Reference acquisition, semantic review, generation and publication are distinct stages.
Only a persisted publishRequestId can enter the existing Composio publisher.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path

from .composio_instagram import InstagramPublisher
from .composio_instagram_image import InstagramImagePublisher
from .config import AppError, Config
from .crm_portal import CrmPortal
from .crm_owned_reference import ComposioOwnedReference
from .crm_production import (creative_evidence, output_kind, prepare_analysis, prepare_production, validate_source_review, validate_production)
from .crm_reference_audio import attach_audio_evidence, review_reference_audio
from .instagram_reference import InstagramResolver, ReferenceError, find_extractor
from .portal import validate_id
from .portal_worker import (brief_fingerprint, codex_command, find_codex, load_json, run_codex, safe_target)
from .store import Store, digest, file_digest, now, write_json
from .telemetry import activity, process_probe

ROOT = Path(__file__).resolve().parents[1]
INTERVAL = 30


def public_failure(error, stage):
    if isinstance(error, ReferenceError) or stage in ('resolving', 'analyzing'):
        return 'No pude leer esta publicación de Instagram.'
    if stage == 'publishing':
        return 'No pude confirmar la publicación de ese contenido.'
    return 'No pude terminar ese contenido; el pedido quedó guardado.'


def publisher_for(package, state):
    kind = package.get('media_type', 'REELS')
    if kind == 'CAROUSEL':
        raise AppError('El carrusel es privado; no hay un publicador compatible habilitado.')
    return (InstagramImagePublisher if kind == 'IMAGE' else InstagramPublisher)(package, state)


def publication_package(options, kind, paths):
    target = options.get('instagram', {})
    keys = ('account', 'instagram_user_id', 'username', 'is_ai_generated')
    if any(key not in target for key in keys):
        raise AppError('Falta la cuenta existente de Composio para preparar la publicación.')
    package = {key: target[key] for key in (*keys, 'api_version') if key in target}
    package['caption_file'] = str(paths['copy'])
    if kind == 'carousel':
        package.update(media_type='CAROUSEL', publicationSupported=False,
                       contact_sheet=str(paths['carousel']), images=[str(path) for path in paths['items']])
    elif kind == 'image':
        package.update(media_type='IMAGE', image=str(paths['image']))
    else:
        if type(target.get('share_to_feed')) is not bool:
            raise AppError('Falta la opción de feed de la cuenta existente.')
        package.update(media_type='REELS', video=str(paths['reel']), cover=str(paths['publication_cover']),
                       share_to_feed=target['share_to_feed'])
    return package


def private_carousel_snapshot(package):
    return {'username': package['username'], 'fingerprint': digest({
        'package': package, 'contact': file_digest(package['contact_sheet']),
        'images': [file_digest(path) for path in package['images']],
        'copy': file_digest(package['caption_file'])})}


class CrmWorker:
    def __init__(self, portal=None, root=None, *, resolver=None, executor=run_codex,
                 source_validator=validate_source_review, output_validator=validate_production,
                 publisher_factory=publisher_for, audio_reviewer=review_reference_audio, asset_reviewer=None,
                 asset_review_validator=None):
        self.root = Path(root or ROOT).resolve()
        self.portal = portal or CrmPortal(root=self.root)
        self.options = self.portal.options
        self.runtime = self.root / 'runtime/crm-content'
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.runtime)
        self.resolver = resolver or InstagramResolver(self.options.get('extractors'),
            authorized_resolver=ComposioOwnedReference(self.options.get('instagram', {})))
        self.executor, self.source_validator, self.output_validator = executor, source_validator, output_validator
        self.publisher_factory = publisher_factory
        self.audio_reviewer = audio_reviewer
        self.asset_reviewer = asset_reviewer
        self.asset_review_validator = asset_review_validator
        self.worker_id = uuid.uuid4().hex
        self.pid = os.getpid()
        self.process_identity = process_probe(self.pid)[1]

    def status(self, state, **fields):
        value = {'state': state, 'pid': self.pid, 'process_identity': self.process_identity,
                 'worker_run_id': self.worker_id, 'updated_at': now(), **fields}
        write_json(self.runtime / 'worker.json', value)

    def stopped(self):
        path = self.runtime / 'worker-stop.json'
        return path.is_file() and load_json(path).get('worker_run_id') == self.worker_id

    def receipt(self, job_id):
        return safe_target(self.runtime, f"{validate_id(job_id)}/production.json")

    def operation(self, job, action, run_id, **body):
        updated = self.portal.operation(job, action, run_id, **body)['job']
        if updated.get('id') != job['id'] or updated.get('organizationId') != self.portal.organization:
            raise AppError('La respuesta pertenece a otro pedido u organización.')
        return updated

    def guard(self, expected, run_id, states):
        current = self.portal.get(expected['id'])['job']
        if (current.get('runId') != run_id or current.get('state') not in states
                or current.get('organizationId') != self.portal.organization
                or current.get('chatId') != expected.get('chatId')
                or current.get('messageId') != expected.get('messageId')
                or current.get('referenceEvidence') != expected.get('referenceEvidence')
                or current.get('instagramUrl') != expected.get('instagramUrl')
                or current.get('sourceType', 'instagram') != expected.get('sourceType', 'instagram')
                or current.get('requestedFormat') != expected.get('requestedFormat')
                or current.get('instructions') != expected.get('instructions')):
            raise AppError('El pedido CRM cambió durante la producción.')
        return current

    def execute(self, executable, workspace, log_path, prompt, agent, job_id):
        last_check, canceled = 0.0, False
        def should_stop():
            nonlocal last_check, canceled
            if self.stopped() or canceled:
                return True
            if time.monotonic() - last_check > 10:
                last_check = time.monotonic()
                canceled = self.portal.get(job_id)['job'].get('state') == 'canceled'
            return canceled
        with activity(self.root, agent, 'Análisis de referencia CRM' if agent == '12-referencias' else 'Producción de contenido CRM',
                      job_id=job_id, source='local_command'):
            self.executor(codex_command(executable, workspace, workspace / 'result.json'),
                          workspace, log_path, should_stop, prompt=prompt)

    def fail(self, job, run_id, record, receipt_path, error, stage):
        record.update(state='failed', stage=stage, error_type=type(error).__name__, detail=str(error), failed_at=now())
        write_json(receipt_path, record)
        (receipt_path.parent / (stage + '-error.log')).write_text(traceback.format_exc(), encoding='utf-8')
        try:
            current = self.portal.get(job['id'])['job']
            if current.get('state') == 'canceled':
                record.update(state='canceled', canceled_at=now())
                write_json(receipt_path, record)
                return {'id': job['id'], 'state': 'canceled'}
            if current.get('runId') == run_id and current.get('state') not in ('ready', 'failed', 'published'):
                self.operation(current, 'fail', run_id, message=public_failure(error, stage))
        except Exception as notify_error:
            record['failure_notification_pending'] = type(notify_error).__name__
            write_json(receipt_path, record)
        return {'id': job['id'], 'state': 'failed', 'message': public_failure(error, stage)}

    @staticmethod
    def assert_asset_review(report, workspace, fingerprint, video_sha256=None):
        """El recibo del host y el export exacto mantienen unidas sus evidencias."""
        if (not isinstance(report, dict) or report.get('version') != 1
                or report.get('state') != 'verified' or report.get('approved') is not True
                or report.get('input_fingerprint') != fingerprint
                or report.get('method') != 'model_vision_source_comparison'):
            raise AppError('La revisión de originales no está verificada para este pedido CRM.')
        asset_ids = report.get('asset_ids')
        if (not isinstance(asset_ids, list) or not all(isinstance(item, str) and item for item in asset_ids)
                or type(report.get('unique_originals')) is not int or report['unique_originals'] < 10
                or len(asset_ids) != report['unique_originals'] or len(set(asset_ids)) != report['unique_originals']):
            raise AppError('El reel no acredita diez originales distintos revisados en el export.')
        for field in ('video_sha256', 'receipt_sha256'):
            value = report.get(field)
            if not isinstance(value, str) or len(value) != 64 or any(char not in '0123456789abcdef' for char in value):
                raise AppError('La revisión de originales no tiene hashes verificables.')
        if video_sha256 is not None and report['video_sha256'] != video_sha256:
            raise AppError('El MP4 cambió después de revisar sus originales; no se entrega.')
        try:
            receipt = Path(report['receipt']).resolve()
            expected = (Path(workspace).parent / 'crm-asset-review').resolve()
            if not receipt.is_relative_to(expected) or not receipt.is_file() or file_digest(receipt) != report['receipt_sha256']:
                raise AppError('El recibo privado de originales cambió o no pertenece al host de este pedido.')
        except (KeyError, TypeError, ValueError, OSError):
            raise AppError('Falta el recibo privado verificable de los originales del reel.') from None

    def review_original_assets(self, workspace, record, receipt_path, job_id):
        reviewer = self.asset_reviewer
        if reviewer is None:
            from .crm_asset_review import review_reel_assets
            reviewer = review_reel_assets
        with activity(self.root, '11-control-calidad', 'Contraste de originales con el reel CRM exportado',
                      job_id=job_id, source='local_command'):
            report = reviewer(workspace, config=Config(root=self.root), expected_input_fingerprint=record['input_fingerprint'])
        self.assert_asset_review(report, workspace, record['input_fingerprint'], file_digest(workspace / 'output/reel.mp4'))
        record['originalAssetsReview'] = report
        write_json(receipt_path, record)
        return report

    def process_one(self, candidate):
        job_id = validate_id(candidate['id'])
        if candidate.get('organizationId') != self.portal.organization:
            raise AppError('El pedido no pertenece a esta organización.')
        if candidate.get('state') == 'publishing':
            return self.publish_one(candidate)
        receipt_path = self.receipt(job_id)
        if candidate.get('state') != 'received' or receipt_path.exists():
            return {'id': job_id, 'state': 'skipped'}
        run_id = 'crm_' + uuid.uuid4().hex
        record = {'id': job_id, 'runId': run_id, 'state': 'claim_pending', 'created_at': now()}
        write_json(receipt_path, record)
        job, stage = candidate, 'resolving'
        try:
            job = self.operation(candidate, 'claim', run_id)
            if job.get('runId') != run_id or job.get('state') != 'resolving':
                raise AppError('No se confirmó la reserva exclusiva del pedido.')
            executable = find_codex()
            if not executable:
                raise AppError('Falta el ejecutor local Codex del agente de contenido.')
            self.status('busy', job_id=job_id, phase=stage)
            record.update(state=stage, job=job)
            write_json(receipt_path, record)
            creative = job.get('sourceType', 'instagram') == 'creative'
            source = None if creative else self.resolver.resolve(job['instagramUrl'], receipt_path.parent / 'reference')
            stage = 'analyzing'
            job = self.operation(job, 'update', run_id, state=stage)
            analysis, review = receipt_path.parent / 'analysis', None
            if creative:
                source_evidence = creative_evidence(job)
            else:
                prepare_analysis(self.root, source, analysis)
                analysis_source_hash = file_digest(analysis / 'source.json')
                self.status('busy', job_id=job_id, phase=stage)
                if source['hasAudio']:
                    with activity(self.root, '11-control-calidad', 'Análisis acústico real de referencia CRM', job_id=job_id, source='local_command'):
                        self.audio_reviewer(analysis, Config(root=self.root))
                audio_manifest = analysis / 'source-audio-review.json'
                audio_hash = file_digest(audio_manifest) if audio_manifest.is_file() else None
                self.execute(executable, analysis, receipt_path.parent / 'analysis.codex.log',
                         'Analizá el medio local de source.json siguiendo AGENTS.md; escribí source-review.json y el resultado estructurado.\n',
                         '12-referencias', job_id)
                if (file_digest(analysis / 'source.json') != analysis_source_hash
                        or (file_digest(audio_manifest) if audio_manifest.is_file() else None) != audio_hash):
                    raise AppError('El manifiesto o la evidencia acústica cambió durante el análisis.')
                attach_audio_evidence(analysis)
                review, source_evidence = self.source_validator(analysis)
            kind = output_kind(job, source)
            stage = 'producing'
            job = self.operation(job, 'update', run_id, state=stage, format=kind,
                                 referenceEvidence=source_evidence, localJob='crm:' + job_id)
            workspace = receipt_path.parent / 'production'
            brief = prepare_production(self.root, job, source, review, workspace, run_id)
            if source and source['hasAudio']:
                shutil.copytree(analysis / 'reference-acoustic', workspace / 'reference-acoustic')
                shutil.copyfile(analysis / 'source-audio-review.json', workspace / 'source-audio-review.json')
            source_manifest_sha = file_digest(workspace / 'source.json') if source else None
            review_sha = file_digest(workspace / 'source-review.json') if source else None
            record.update(state=stage, kind=kind, workspace=str(workspace), sourceEvidence=source_evidence,
                          input_fingerprint=brief['input_fingerprint'])
            write_json(receipt_path, record)
            self.status('busy', job_id=job_id, phase=stage)
            noun = {'image': 'imagen estática', 'reel': 'reel', 'carousel': 'secuencia de láminas del carrusel'}[kind]
            self.execute(executable, workspace, receipt_path.parent / 'production.codex.log',
                         f'Producí la {noun} de brief.json siguiendo AGENTS.md y source-review.json; entregá archivos reales y el reporte estructurado.\n',
                         '09-montaje' if kind == 'reel' else '04-director-visual', job_id)
            current_brief = load_json(workspace / 'brief.json')
            if (brief_fingerprint(current_brief) != record['input_fingerprint']
                    or source and (file_digest(workspace / 'source.json') != source_manifest_sha
                                   or file_digest(workspace / 'source-review.json') != review_sha)):
                raise AppError('Las entradas cambiaron durante la producción CRM.')
            return self.finish_production(job, record, receipt_path)
        except Exception as error:
            return self.production_failure(job, record, receipt_path, error, stage)

    def production_failure(self, job, record, receipt_path, error, stage):
        # A lost delivery response is reconciled by read, without repeating an upload.
        if record.get('state') == 'delivery_pending':
            try:
                current = self.portal.get(job['id'])['job']
                if (current.get('state') == 'ready' and current.get('runId') == record['runId']
                        and current.get('organizationId') == self.portal.organization
                        and current.get('result', {}).get('assetId') == record['result']['assetId']):
                    record.update(state='ready', ready_at=now())
                    write_json(receipt_path, record)
                    return {'id': job['id'], 'state': 'ready', 'kind': record['kind']}
            except Exception:
                pass
        return self.fail(job, record['runId'], record, receipt_path, error, stage)

    def finish_production(self, job, record, receipt_path, *, original_assets_review=None, verify_inputs=None):
        """One reviewed delivery boundary for new production and explicit adoption."""
        job_id, run_id, kind = job['id'], record['runId'], record['kind']
        workspace, source_evidence = Path(record['workspace']), record['sourceEvidence']
        if verify_inputs:
            verify_inputs()
        try:
            paths, output_evidence = self.output_validator(workspace, kind)
        except AppError as error:
            if kind != 'reel' or getattr(error, 'code', '') != 'review_pending':
                raise
            # Antes de consumir revisión audiovisual completa, acreditar las fuentes
            # autorizadas y su aparición real en el export. needs_material no entra aquí.
            if original_assets_review is None:
                original_assets_review = self.review_original_assets(workspace, record, receipt_path, job_id)
            if verify_inputs:
                verify_inputs()
            job = self.guard(job, run_id, ('producing',))
            from .perceptual_review import review_workspace
            with activity(self.root, '11-control-calidad', 'Revisión completa del reel CRM exportado', job_id=job_id, source='local_command'):
                review_workspace(workspace, config=Config(root=self.root))
            paths, output_evidence = self.output_validator(workspace, kind)
        if verify_inputs:
            verify_inputs()
        if kind == 'reel':
            if original_assets_review is None:
                original_assets_review = self.review_original_assets(workspace, record, receipt_path, job_id)
            self.assert_asset_review(original_assets_review, workspace, record['input_fingerprint'], output_evidence['sha256'])
            if file_digest(paths['reel']) != original_assets_review['video_sha256']:
                raise AppError('El MP4 exportado ya no coincide con la revisión de originales.')
            output_evidence = {**output_evidence, 'originalAssetsReview': original_assets_review,
                               'originalAssetsReviewSha256': original_assets_review['receipt_sha256']}
        package = publication_package(self.options, kind, paths)
        snap = (private_carousel_snapshot(package) if kind == 'carousel' else
                self.publisher_factory(package, receipt_path.parent / 'publication/state.json').snapshot())
        package_path = receipt_path.parent / 'publication/package.json'
        write_json(package_path, package)
        record.update(state='verified', outputEvidence=output_evidence,
                      paths={key: [str(p) for p in path] if isinstance(path, list) else str(path) for key, path in paths.items()},
                      publicationFingerprint=snap['fingerprint'], package=str(package_path),
                      package_sha256=file_digest(package_path))
        write_json(receipt_path, record)
        job = self.guard(job, run_id, ('producing',))
        if verify_inputs:
            verify_inputs()
            job = self.guard(job, run_id, ('producing',))
        if kind == 'reel':
            # Comprobar también después de preparar el paquete y consultar el estado remoto.
            self.assert_asset_review(original_assets_review, workspace, record['input_fingerprint'], output_evidence['sha256'])
            if file_digest(paths['reel']) != original_assets_review['video_sha256']:
                raise AppError('El MP4 cambió antes de la carga; se conserva sin entregar.')
        asset_id = self.portal.upload(job_id, run_id, kind, paths[kind], output_evidence['sha256'])
        thumbnail = (self.portal.upload(job_id, run_id, 'thumbnail', paths['thumbnail'], file_digest(paths['thumbnail']))
                     if kind == 'reel' else None)
        body = {'kind': kind, 'assetId': asset_id, 'localJob': 'crm:' + job_id,
                'evidence': {'source': source_evidence, 'output': {key: output_evidence[key] for key in ('sha256', 'visualReview', 'audioReview', 'items') if key in output_evidence}},
                'caption': Path(paths['copy']).read_text(encoding='utf-8-sig').strip(),
                'publicationTarget': {'platform': 'instagram', 'username': snap['username']},
                'publicationFingerprint': snap['fingerprint']}
        if kind == 'carousel':
            body['publicationSupported'] = False
            body['items'] = [{'index': index, 'kind': 'image', 'sha256': file_digest(path),
                              'assetId': self.portal.upload(job_id, run_id, 'image', path, file_digest(path))}
                             for index, path in enumerate(paths['items'])]
        if thumbnail:
            body['thumbnailId'] = thumbnail
        record.update(state='delivery_pending', result=body)
        write_json(receipt_path, record)
        job = self.operation(job, 'result', run_id, **body)
        if job['state'] != 'ready':
            raise AppError('Reels no confirmó la entrega CRM.')
        record.update(state='ready', ready_at=now())
        write_json(receipt_path, record)
        return {'id': job_id, 'state': 'ready', 'kind': kind}

    def validate_saved_assets(self, workspace, report, fingerprint):
        validator = self.asset_review_validator
        if validator is None:
            from .crm_asset_review import validate_saved_reel_assets
            validator = validate_saved_reel_assets
        verified = validator(workspace, report, config=Config(root=self.root), expected_input_fingerprint=fingerprint)
        if verified != report:
            raise AppError('La revisión guardada de originales cambió de identidad.')
        self.assert_asset_review(report, workspace, fingerprint, file_digest(workspace / 'output/reel.mp4'))

    @staticmethod
    def same_adoption_request(parent, child):
        keys = ('organizationId', 'chatId', 'sourceType', 'instagramUrl', 'instructions', 'requestedFormat')
        if (any(key not in parent or key not in child or parent[key] != child[key] for key in keys)
                or parent['sourceType'] != 'instagram' or parent['requestedFormat'] not in ('auto', 'reel')
                or not parent['chatId'] or not parent['instagramUrl']):
            raise AppError('El hijo no conserva exactamente la organización, chat y solicitud de origen.')

    @staticmethod
    def no_prior_delivery(job):
        if any(job.get(key) for key in ('result', 'publication', 'publishRequestId', 'publicationFingerprint', 'package')):
            raise AppError('No se adopta un pedido que ya tiene entrega o autorización de publicación.')

    @staticmethod
    def adoption_reference(evidence):
        # Site deliberately persists only this exact reel reference contract.
        # Acquisition/provenance fields remain checked in full against the host receipt.
        if evidence.get('kind') != 'reel':
            raise AppError('Esta recuperación sólo admite una referencia reel ya analizada.')
        fields = ('url', 'kind', 'sha256', 'visualReview', 'framesAnalyzed', 'hasAudio')
        return {**{key: evidence[key] for key in fields}, 'audioReview': evidence.get('audioReview') is True}

    def adoption_source(self, source_id, child, expected_sha):
        path = self.receipt(source_id)
        parent = load_json(path)
        previous = self.portal.get(source_id)['job']
        self.no_prior_delivery(parent)
        self.no_prior_delivery(parent.get('job', {}))
        self.no_prior_delivery(previous)
        if (parent.get('id') != source_id or parent.get('state') != 'failed' or parent.get('stage') != 'producing'
                or parent.get('kind') != 'reel' or parent.get('adoption')
                or previous.get('id') != source_id or previous.get('state') not in ('failed', 'canceled')
                or previous.get('format') != 'reel' or previous.get('organizationId') != self.portal.organization
                or previous.get('state') == 'failed' and previous.get('runId') != parent.get('runId')
                or list(path.parent.glob('upload-*.json')) or (path.parent / 'publication').exists()):
            raise AppError('El origen no es un reel fallido antes de cualquier entrega o publicación.')
        self.same_adoption_request(parent.get('job', {}), previous)
        self.same_adoption_request(previous, child)
        if source_id == child.get('id') or previous.get('messageId') == child.get('messageId'):
            raise AppError('La recuperación requiere un hijo con otro mensaje de origen.')
        workspace = safe_target(path.parent, 'production')
        if Path(parent.get('workspace', '')).resolve() != workspace.resolve():
            raise AppError('El workspace guardado no pertenece al padre.')
        brief = load_json(safe_target(workspace, 'brief.json'))
        fingerprint = parent.get('input_fingerprint')
        if (brief.get('id') != source_id or brief.get('run_id') != parent.get('runId')
                or brief.get('organizationId') != self.portal.organization
                or brief.get('channel') != 'crm' or brief.get('format') != 'reel'
                or brief.get('input_fingerprint') != fingerprint or brief_fingerprint(brief) != fingerprint
                or brief.get('source_review_sha256') != file_digest(safe_target(workspace, 'source-review.json'))
                or file_digest(safe_target(workspace, 'output/reel.mp4')) != expected_sha):
            raise AppError('Las entradas o el MP4 ya no coinciden con el recibo fallido.')
        source = load_json(safe_target(workspace, 'source.json'))
        if brief.get('source') != {key: source[key] for key in ('url', 'kind', 'sha256')}:
            raise AppError('La referencia del brief cambió desde la producción.')
        _, evidence = self.source_validator(workspace, require_result=False)
        if (evidence != parent.get('sourceEvidence') or evidence.get('url') != previous.get('instagramUrl')
                or self.adoption_reference(evidence) != previous.get('referenceEvidence')):
            raise AppError('La evidencia de origen ya no corresponde al pedido fallido.')
        report = parent.get('originalAssetsReview')
        self.validate_saved_assets(workspace, report, fingerprint)
        return parent, workspace, report

    def adopt_review(self, source_id, target_id, expected_sha):
        """Explicit operator-only adoption; never called by the queue or a retry loop."""
        source_id, target_id = validate_id(source_id), validate_id(target_id)
        if not isinstance(expected_sha, str) or len(expected_sha) != 64 or any(c not in '0123456789abcdef' for c in expected_sha):
            raise AppError('La adopción exige el SHA-256 exacto del MP4.')
        with self.store.lock('crm-worker'):
            return self._adopt_review(source_id, target_id, expected_sha)

    def _adopt_review(self, source_id, target_id, expected_sha):
        target_path = self.receipt(target_id)
        child = self.portal.get(target_id)['job']
        if target_path.exists():
            prior = load_json(target_path)
            adoption = prior.get('adoption', {})
            local_export = safe_target(self.receipt(source_id).parent, 'production/output/reel.mp4')
            # An identical completed command is an observation, never another delivery.
            if (adoption.get('sourceId') == source_id and adoption.get('video_sha256') == expected_sha
                    and prior.get('state') == 'ready' and child.get('state') == 'ready'
                    and child.get('organizationId') == self.portal.organization and child.get('runId') == prior.get('runId')
                    and child.get('result', {}).get('assetId') == prior.get('result', {}).get('assetId')
                    and child.get('result', {}).get('sha256') == expected_sha
                    and prior.get('outputEvidence', {}).get('sha256') == expected_sha
                    and local_export.is_file() and file_digest(local_export) == expected_sha):
                self.same_adoption_request(prior.get('job', {}), child)
                return {'id': target_id, 'state': 'ready', 'kind': 'reel', 'alreadyAdopted': True}
            raise AppError('El hijo ya tiene un intento registrado; no se repite una revisión o carga incierta.')
        self.no_prior_delivery(child)
        if (child.get('id') != target_id or child.get('state') != 'received' or child.get('runId')
                or child.get('referenceEvidence') or child.get('organizationId') != self.portal.organization
                or child.get('format') != child.get('requestedFormat')
                or list(target_path.parent.glob('upload-*.json')) or (target_path.parent / 'publication').exists()):
            raise AppError('El destino debe ser un hijo recibido sin ejecución, entrega ni cargas anteriores.')
        parent, workspace, report = self.adoption_source(source_id, child, expected_sha)
        source_path = self.receipt(source_id)
        frozen = [source_path, safe_target(source_path.parent, 'production-assets.json')]
        for name in ('brief.json', 'source.json', 'source-review.json', 'output/reel.mp4', 'output/plan.json',
                     'output/guion.txt', 'output/copy.txt', 'output/portada.png', 'output/portada.jpg'):
            frozen.append(safe_target(workspace, name))
        if (workspace / 'source-audio-review.json').is_file():
            frozen.append(safe_target(workspace, 'source-audio-review.json'))
        refs = [{'path': str(path), 'sha256': file_digest(path)} for path in frozen]
        run_id = 'crm_adopt_' + uuid.uuid4().hex
        record = {'id': target_id, 'runId': run_id, 'state': 'claim_pending', 'created_at': now(), 'kind': 'reel',
                  'job': child, 'workspace': str(workspace), 'input_fingerprint': parent['input_fingerprint'],
                  'sourceEvidence': parent['sourceEvidence'], 'originalAssetsReview': report,
                  'adoption': {'version': 1, 'sourceId': source_id, 'sourceRunId': parent['runId'],
                               'video_sha256': expected_sha, 'inputs': refs, 'requested_at': now()}}
        write_json(target_path, record)
        # Preserve the failure and pre-review declarations before the legitimate reviewer updates QA/result.
        backups = []
        for name, original in (('production.json', source_path), ('QA.json', workspace / 'output/QA.json'),
                               ('result.json', workspace / 'result.json')):
            backup = safe_target(target_path.parent, 'adoption-source/' + name)
            backup.parent.mkdir(parents=True, exist_ok=True)
            if backup.exists():
                raise AppError('La copia de procedencia ya existe; no se sobrescribe.')
            shutil.copyfile(original, backup)
            sha = file_digest(original)
            if file_digest(backup) != sha:
                raise AppError('La copia de procedencia no conserva el archivo original.')
            backups.append({'path': str(backup), 'sha256': sha})
        record['adoption']['backups'] = backups
        write_json(target_path, record)
        def verify_inputs():
            for ref in refs:
                if file_digest(ref['path']) != ref['sha256']:
                    raise AppError('Una entrada adoptada cambió durante la recuperación.')
            self.adoption_source(source_id, child, expected_sha)
        job = child
        try:
            verify_inputs()
            job = self.operation(child, 'claim', run_id)
            job = self.guard(child, run_id, ('resolving',))
            job = self.operation(job, 'update', run_id, state='analyzing')
            job = self.operation(job, 'update', run_id, state='producing', format='reel',
                                 referenceEvidence=parent['sourceEvidence'], localJob='crm:' + target_id)
            job = self.guard({**child, 'referenceEvidence': self.adoption_reference(parent['sourceEvidence'])}, run_id, ('producing',))
            record.update(state='producing', job=job)
            write_json(target_path, record)
            return self.finish_production(job, record, target_path, original_assets_review=report, verify_inputs=verify_inputs)
        except Exception as error:
            return self.production_failure(job, record, target_path, error, 'producing')

    def publish_one(self, candidate):
        if candidate.get('result', {}).get('publicationSupported') is False or candidate.get('result', {}).get('kind') == 'carousel':
            raise AppError('La publicación del carrusel no está habilitada; el paquete privado se conserva.')
        job_id = validate_id(candidate['id'])
        base = self.receipt(job_id).parent
        receipt_path = base / 'publication/request.json'
        request_id = candidate.get('publishRequestId')
        if not request_id:
            raise AppError('No hay una orden de publicación para este contenido.')
        record = load_json(receipt_path) if receipt_path.is_file() else {
            'id': job_id, 'runId': 'crm_publish_' + uuid.uuid4().hex, 'state': 'claim_pending',
            'publishRequestId': request_id, 'created_at': now(), 'started_seconds': time.time()}
        if record.get('publishRequestId') != request_id:
            raise AppError('La orden de publicación cambió; no se repetirá un envío.')
        if record.get('state') in ('failed', 'published'):
            return {'id': job_id, 'state': record['state']}
        run_id, job = record['runId'], candidate
        write_json(receipt_path, record)
        try:
            if not candidate.get('runId'):
                job = self.operation(candidate, 'claim', run_id)
            job = self.guard(job, run_id, ('publishing',))
            production = load_json(self.receipt(job_id))
            if production.get('state') != 'ready' or job.get('result', {}).get('assetId') != production.get('result', {}).get('assetId'):
                raise AppError('La orden no corresponde al borrador exacto preparado.')
            package_path = Path(production['package'])
            if (not package_path.resolve().is_relative_to(base.resolve())
                    or file_digest(package_path) != production.get('package_sha256')):
                raise AppError('El paquete de publicación cambió desde la vista previa.')
            package = load_json(package_path)
            publisher = self.publisher_factory(package, base / 'publication/state.json')
            fingerprint = production['publicationFingerprint']
            if publisher.snapshot()['fingerprint'] != fingerprint or job.get('result', {}).get('publicationFingerprint') != fingerprint:
                raise AppError('La cuenta, el copy o el archivo cambiaron desde la autorización.')
            self.status('busy', job_id=job_id, phase='publishing')
            # This is the only social-writing call, reachable only from a real CRM command.
            with activity(self.root, '08-publicador', 'Publicación CRM autorizada por WhatsApp', job_id=job_id, source='local_command'):
                result = publisher.publish(fingerprint)
            if result.get('state') in ('published_verified', 'already_published'):
                if not result.get('published_url') or not result.get('media_id'):
                    raise AppError('La publicación existente necesita reconciliar su ID.')
                job = self.operation(job, 'published', run_id, publicationUrl=result['published_url'],
                                     externalId=result['media_id'], publicationFingerprint=fingerprint)
                record.update(state='published', publication=result, published_at=now())
            elif result.get('state') == 'processing':
                if time.time() - record['started_seconds'] > 300:
                    raise AppError('Instagram continúa procesando el contenedor; conservar su ID y revisar sin repetirlo.')
                record.update(state='processing', next_poll=time.time() + 60, container_id=result.get('container_id'))
            else:
                raise AppError('El publicador no confirmó una operación verificable.')
            write_json(receipt_path, record)
            return {'id': job_id, 'state': record['state']}
        except Exception as error:
            try:
                current = self.portal.get(job_id)['job']
                if current.get('state') == 'published':
                    record.update(state='published', published_at=now())
                    write_json(receipt_path, record)
                    return {'id': job_id, 'state': 'published'}
            except Exception:
                pass
            return self.fail(job, run_id, record, receipt_path, error, 'publishing')

    def once(self):
        # The worker lock excludes an active sibling. A previous crashed generation is
        # reconciled, never rerun from scratch or silently left claimed forever.
        for path in sorted(self.runtime.glob('*/production.json')):
            record = load_json(path)
            if record.get('state') in ('ready', 'failed', 'canceled') and not record.get('failure_notification_pending'):
                continue
            current = self.portal.get(record['id'])['job']
            if current.get('state') == 'canceled':
                record.update(state='canceled', canceled_at=now())
                record.pop('failure_notification_pending', None)
                write_json(path, record)
                continue
            expected_result = record.get('result', {})
            if (current.get('state') in ('ready', 'publishing', 'published') and expected_result.get('assetId')
                    and current.get('result', {}).get('assetId') == expected_result['assetId']
                    and current.get('result', {}).get('sha256') == record.get('outputEvidence', {}).get('sha256')):
                record.update(state='ready', reconciled_at=now())
                record.pop('failure_notification_pending', None)
                write_json(path, record)
                continue
            if current.get('state') == 'failed':
                record.update(state='failed', reconciled_at=now())
                record.pop('failure_notification_pending', None)
                write_json(path, record)
                continue
            run_id = record['runId']
            if current.get('state') == 'received' and not current.get('runId'):
                current = self.operation(current, 'claim', run_id)
            if current.get('runId') == run_id and current.get('state') in ('resolving', 'analyzing', 'producing'):
                error = AppError('La ejecución local se interrumpió; se conserva el material sin regenerar automáticamente.')
                return self.fail(current, run_id, record, path, error, record.get('stage', record.get('state', 'producing')))
            record.update(state='failed', detail='El pedido cambió de ejecución; requiere reconciliación del operador.', reconciled_at=now())
            write_json(path, record)
        # Claimed publications are absent from the unclaimed remote list. Continue only
        # our own durable receipt; never create another social container after a crash.
        for path in sorted(self.runtime.glob('*/publication/request.json')):
            receipt = load_json(path)
            if receipt.get('failure_notification_pending'):
                current = self.portal.get(receipt['id'])['job']
                if current.get('state') in ('failed', 'published'):
                    receipt.update(state=current['state'], reconciled_at=now())
                    receipt.pop('failure_notification_pending', None)
                    write_json(path, receipt)
                    return {'id': receipt['id'], 'state': receipt['state']}
                if current.get('state') == 'publishing' and current.get('runId') == receipt['runId']:
                    # Retry only the status notification. Never retry the social write.
                    self.operation(current, 'fail', receipt['runId'], message=public_failure(AppError('pending'), 'publishing'))
                    receipt.pop('failure_notification_pending', None)
                    write_json(path, receipt)
                    return {'id': receipt['id'], 'state': 'failed'}
                continue
            if receipt.get('state') in ('processing', 'claim_pending') and receipt.get('next_poll', 0) <= time.time():
                job = self.portal.get(receipt['id'])['job']
                if job.get('state') == 'publishing':
                    return self.publish_one(job)
        for job in self.portal.list():
            if self.stopped():
                break
            if job['state'] == 'publishing' or not self.receipt(job['id']).exists():
                return self.process_one(job)
        return {'state': 'idle'}

    def run(self, once=False):
        with self.store.lock('crm-worker'):
            self.status('idle')
            try:
                while not self.stopped():
                    try:
                        result = self.once()
                        self.status('idle', last_result=result)
                    except Exception as error:
                        self.status('blocked', message='La conexión CRM requiere revisión técnica.', error_type=type(error).__name__)
                        (self.runtime / 'worker-error.log').write_text(traceback.format_exc(), encoding='utf-8')
                    if once:
                        break
                    for _ in range(INTERVAL):
                        if self.stopped():
                            break
                        time.sleep(1)
            finally:
                self.status('stopped')


def read_status(root=ROOT):
    path = Path(root) / 'runtime/crm-content/worker.json'
    if not path.is_file():
        return {'state': 'not_started', 'running': False}
    value = load_json(path)
    alive, identity = process_probe(value.get('pid'))
    value['running'] = alive is True and bool(identity) and identity == value.get('process_identity') and value.get('state') != 'stopped'
    if not value['running'] and value['state'] != 'stopped':
        value['state'] = 'interrupted'
    return value


def check(root=ROOT):
    portal = CrmPortal(root=root)
    extractors = {name: bool(find_extractor(name, portal.options.get('extractors', {}).get(name))) for name in ('gallery-dl', 'yt-dlp')}
    result = {'channel': 'crm', 'organizationId': portal.organization, 'codex': bool(find_codex()),
              'ffmpeg': bool(shutil.which('ffmpeg')), 'ffprobe': bool(shutil.which('ffprobe')), 'extractors': extractors,
              'publication_configured': all(key in portal.options.get('instagram', {}) for key in ('account', 'instagram_user_id', 'username', 'is_ai_generated')),
              'remote_queue_reachable': isinstance(portal.list(), list)}
    result['ready'] = all(result[key] for key in ('codex', 'ffmpeg', 'ffprobe', 'publication_configured', 'remote_queue_reachable')) and extractors['gallery-dl']
    result['note'] = 'Verifica herramientas y conexión; no genera, no publica y no acredita lectura de una publicación concreta.'
    return result


def start(root=ROOT):
    root = Path(root)
    status = read_status(root)
    if status['running']:
        return status
    capabilities = check(root)
    if not capabilities['ready']:
        raise AppError('Faltan herramientas o conexión para iniciar el canal CRM; ejecutá check.')
    runtime = root / 'runtime/crm-content'
    runtime.mkdir(parents=True, exist_ok=True)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
    with (runtime / 'worker.log').open('a', encoding='utf-8') as output:
        process = subprocess.Popen([sys.executable, '-m', 'marketing.crm_worker', 'run'], cwd=root,
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=output, creationflags=flags,
                                   start_new_session=os.name != 'nt')
    for _ in range(50):
        status = read_status(root)
        if status['running']:
            return status
        if process.poll() is not None:
            raise AppError('El ejecutor CRM no pudo iniciarse; revisar runtime/crm-content/worker.log.')
        time.sleep(.1)
    raise AppError('El inicio del ejecutor CRM quedó sin confirmar; consultá status antes de repetirlo.')


def stop(root=ROOT):
    status = read_status(root)
    if status['running']:
        write_json(Path(root) / 'runtime/crm-content/worker-stop.json', {'worker_run_id': status['worker_run_id'], 'requested_at': now()})
        return {'state': 'stop_requested', 'pid': status['pid']}
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'start', 'stop', 'status', 'run', 'once', 'adopt-review'))
    parser.add_argument('--from', dest='source_id')
    parser.add_argument('--to', dest='target_id')
    parser.add_argument('--sha256', dest='video_sha256')
    args = parser.parse_args(argv)
    adoption_args = (args.source_id, args.target_id, args.video_sha256)
    if args.action == 'adopt-review' and not all(adoption_args):
        parser.error('adopt-review requiere --from, --to y --sha256.')
    if args.action != 'adopt-review' and any(adoption_args):
        parser.error('--from, --to y --sha256 sólo corresponden a adopt-review.')
    try:
        if args.action == 'adopt-review':
            result = CrmWorker().adopt_review(*adoption_args)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get('state') == 'ready' else 1
        if args.action in ('run', 'once'):
            CrmWorker().run(once=args.action == 'once')
            return 0
        result = {'check': check, 'start': start, 'stop': stop, 'status': read_status}[args.action]()
        print(json.dumps(result, ensure_ascii=False))
        return 1 if args.action == 'check' and not result['ready'] else 0
    except AppError as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
