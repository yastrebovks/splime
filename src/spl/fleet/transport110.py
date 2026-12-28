"""Selected Server-only, bounded single-attempt HTTP. No peer/local fallback."""
from __future__ import annotations
from urllib.parse import urlsplit,quote
from contextlib import contextmanager
import time
from spl.fleet import FleetError, identifier, wire


SAFE_CODES=frozenset(('fleet_terminal_owner_permission_required','fleet_terminal_recovery_required','fleet_terminal_upgrade_required','fleet_terminal_recovery_not_required','fleet_observation_required','fleet_observation_stale','fleet_console_version_incompatible','fleet_origin_history_missing','fleet_origin_retry_exhausted','fleet_credential_revoked','fleet_connection_mismatch','fleet_worker_disabled', 'fleet_terminal_reporting_expired', 'fleet_reenrollment_required', 'fleet_account_allowance_exhausted', 'fleet_account_mismatch', 'fleet_allowance_conflict', 'fleet_allowance_metric_invalid', 'fleet_authority_invalid', 'fleet_authorization_revision_changed', 'fleet_billing_profile_unsupported', 'fleet_binding_changed', 'fleet_blob_corrupt', 'fleet_blob_expired', 'fleet_blob_scope_denied', 'fleet_blob_too_large', 'fleet_blob_unavailable', 'fleet_cancel_binding_changed', 'fleet_ceiling_exceeded', 'fleet_code_pin_mismatch', 'fleet_connection_binding_changed', 'fleet_connection_mode_conflict', 'fleet_credential_expired', 'fleet_credential_mismatch', 'fleet_credential_required', 'fleet_current_online_go_required', 'fleet_deadline_exceeds_policy', 'fleet_deadline_expired', 'fleet_delivery_attempt_changed', 'fleet_delivery_attempt_required', 'fleet_delivery_digest_mismatch', 'fleet_delivery_not_found', 'fleet_delivery_version_incompatible', 'fleet_device_credential_required', 'fleet_end_receipt_required', 'fleet_enrollment_denied', 'fleet_enrollment_expiry_invalid', 'fleet_envelope_unsupported', 'fleet_environment_pin_mismatch', 'fleet_epoch_mismatch', 'fleet_go_denied', 'fleet_go_receipt_required', 'fleet_go_required', 'fleet_idempotency_conflict', 'fleet_input_pin_mismatch', 'fleet_input_too_large', 'fleet_inputs_unsupported', 'fleet_installation_mismatch', 'fleet_invalid_identity', 'fleet_invalid_projection', 'fleet_invalid_schema', 'fleet_late_projection', 'fleet_mandatory_feature_unsupported', 'fleet_master_token_forbidden', 'fleet_operation_key_required', 'fleet_origin_denied', 'fleet_origin_mismatch', 'fleet_output_policy_unsupported', 'fleet_output_too_large', 'fleet_payload_too_large', 'fleet_pin_invalid', 'fleet_platform_unsupported', 'fleet_policy_expired', 'fleet_profile_unsupported', 'fleet_reenrollment_ambiguous', 'fleet_reenrollment_requires_revoke', 'fleet_reenrollment_unsettled', 'fleet_remote_execution_disabled', 'fleet_resource_envelope_insufficient', 'fleet_restored_binding_archived', 'fleet_result_receipt_required', 'fleet_result_unavailable', 'fleet_retention_invalid', 'fleet_revision_conflict', 'fleet_runtime_unsupported', 'fleet_settlement_conflict', 'fleet_storage_backpressure', 'fleet_target_mismatch', 'fleet_target_receipt_required', 'fleet_target_run_required', 'fleet_transport_scope_denied', 'fleet_transport_unknown', 'fleet_usage_exceeds_envelope', 'fleet_usage_unknown', 'fleet_version_incompatible'))

class FleetTransport:
    def __init__(self,authority,credential,*,client=None):
        u=urlsplit(authority)
        if u.username or u.password or u.query or u.fragment or not u.hostname or u.scheme not in ('http','https') or (u.scheme=='http' and u.hostname not in ('127.0.0.1','localhost','::1')):
            raise FleetError('fleet_authority_invalid')
        if not isinstance(credential,str) or not 1<=len(credential)<=256:raise FleetError('fleet_credential_required',403)
        self.authority=authority.rstrip('/')
        if client is None:
            from spl.daemon.remote_client import ServerClient
            client=ServerClient(self.authority,credential,request_timeout_seconds=5)
        if getattr(client,'user_token',None):raise FleetError('fleet_master_token_forbidden',403)
        self.client=client;self._window=None

    @contextmanager
    def control_window(self,deadline,*,max_calls=64):
        if self._window is not None:raise FleetError('fleet_control_window_conflict',409)
        self._window=[deadline,max_calls]
        try:yield
        finally:self._window=None

    def call(self,method,path,payload=None,*,key=None,_offline=False):
        if not path.startswith('/device-fleet/v1/'):raise FleetError('fleet_transport_scope_denied',403)
        encoder=wire;limit=32768;safe=SAFE_CODES
        if _offline:
            if not (path.startswith('/device-fleet/v1/offline') or path=='/device-fleet/v1/device/offline-sync'):
                raise FleetError('fleet_transport_scope_denied',403)
            from .offline114 import offline_wire,WIRE_MAX,SAFE_CODES as offline_codes
            encoder=offline_wire;limit=WIRE_MAX;safe=safe|offline_codes
        if payload is not None:encoder(payload)
        allowance=5
        if self._window is not None:
            allowance=min(5,self._window[0]-time.monotonic())
            if allowance<=0 or self._window[1]<=0:raise FleetError('fleet_controller_budget_exhausted',409)
            self._window[1]-=1
        try:
            result=self.client._json_request(method,path,payload,
                extra_headers=({'Idempotency-Key':identifier(key)} if key else None),
                allow_transport_retries=False,max_transport_attempts=1,
                max_request_bytes=limit,max_response_bytes=limit,
                compact_json=True,absolute_deadline_seconds=allowance)
        except Exception as exc:
            # Never include credential/URL/payload or untrusted Server error text.
            code=getattr(exc,'code',None)
            if code not in safe:code='fleet_transport_unknown'
            raise FleetError(code,getattr(exc,'status_code',getattr(exc,'status',503)) or 503) from None
        encoder(result)
        if self._window is not None and time.monotonic()>=self._window[0]:raise FleetError('fleet_transport_unknown',503)
        return result

    def submit(self,submission):return self.call('POST','/device-fleet/v1/tasks',submission,key=submission['request']['operation_key'])
    def read(self,key):return self.call('GET','/device-fleet/v1/tasks/'+quote(identifier(key),safe=''))
    def cancel(self,key):return self.call('POST','/device-fleet/v1/tasks/'+quote(identifier(key),safe='')+'/cancel',{})
    def poll(self,after=0):return self.call('POST','/device-fleet/v1/device/poll',dict(after=after))
    def device_read(self,key):return self.call('GET','/device-fleet/v1/device/tasks/'+quote(identifier(key),safe=''))
    def go(self,key,attempt):return self.call('POST','/device-fleet/v1/device/tasks/'+quote(identifier(key),safe='')+'/go',dict(attempt_id=attempt))
    def report(self,key,revision,report):return self.call('POST','/device-fleet/v1/device/tasks/'+quote(identifier(key),safe='')+'/report',dict(expected_revision=revision,report=report))
    def blob(self,ref,role):return self.call('POST','/device-fleet/v1/device/blobs/read',dict(ref=ref,role=role))
    def result(self,key,attempt,encoded):return self.call('POST','/device-fleet/v1/device/tasks/'+quote(identifier(key),safe='')+'/result',dict(attempt_id=attempt,encoded=encoded))


    def console_supported(self):
        # Negotiate before evaluating local optional snapshot dependencies.
        if not hasattr(self,'_console112_supported'):
            caps=self.call('GET','/device-fleet/v1/headless-capabilities')
            c=caps.get('console',{})
            self._console112_supported=(isinstance(c,dict) and c.get('contract')=='spl.device_fleet.console/v1' and c.get('schema_min')==1 and c.get('schema_max')==1 and c.get('observation') is True)
        return self._console112_supported

    def observe_console(self,value):
        if self.console_supported():return self.call('POST','/device-fleet/v1/device/console-observation',value)
        return None

    def offline_supported(self):
        if not hasattr(self,'_offline114_supported'):
            from .offline114 import CONTRACT
            caps=self.call('GET','/device-fleet/v1/headless-capabilities')
            c=caps.get('offline',{})
            self._offline114_supported=isinstance(c,dict) and c.get('contract')==CONTRACT and c.get('schema_min')==1 and c.get('schema_max')==1
        return self._offline114_supported

    def offline_sync(self,value):
        from .offline114 import validate_sync
        return self.call('POST','/device-fleet/v1/device/offline-sync',validate_sync(value),_offline=True)

    def inference(self, user_token, operation, payload):
        """One authenticated request to this exact Server. Never retry a lost GO."""
        from spl.daemon.remote_client import ServerClientError
        from .inference import OPERATIONS, wire_profile, RECOVERY_PROFILE
        if identifier(operation) not in OPERATIONS:
            raise FleetError("capability_missing", 409)
        if (getattr(self.client, "base_url", None) != self.authority or
                not isinstance(user_token, str) or not user_token or len(user_token)>256):
            raise FleetError("fleet_binding_changed", 403)
        wire(payload)
        headers={"X-SPL-User-Token":user_token,"X-SPL-Inference":wire_profile(operation,payload)}
        if operation=="go":
            headers["X-SPL-Launch"]=RECOVERY_PROFILE
        try:
            response = self.client._json_request("POST", "/device-fleet/v1/inference/"+identifier(operation),
                payload, extra_headers=headers,
                allow_transport_retries=False, max_transport_attempts=1, compact_json=True,
                max_request_bytes=32768, max_response_bytes=32768, absolute_deadline_seconds=4)
        except (OSError, ServerClientError, ValueError) as exc:
            safe = SAFE_CODES | {"capability_missing","pool_changed","not_found","grant_expired",
                                 "stale_attempt","quota_exceeded","busy","unread_result","content_unavailable","sequence_invalid"}
            code = getattr(exc,"code",None)
            raise FleetError(code if code in safe else "fleet_transport_unknown",
                             getattr(exc,"status_code",None) or 503) from None
        wire(response)
        if type(response) is not dict:
            raise FleetError("fleet_invalid_schema")
        if operation=="catalog" and (response.get("decisions")!=2 or response.get("confirm_refusal") is not True):
            raise FleetError("capability_missing",409)
        return response
