"""Content-free error contracts; never include arbitrary exception messages."""
MESSAGES={
 'outcome_uncertain':'The database commit outcome could not be verified. Read the original action receipt and canonical records before any retry.',
 'request_rejected':'The request is unavailable, invalid or changed. Nothing in this transaction was committed; retrieve the current receipt and exact record.',
 'journal_text_restricted':'Journal text is empty or explicitly restricted to local storage. Preserve the source; do not substitute words.',
 'preview_expired':'This preview has expired. Prepare a fresh exact preview and obtain fresh owner approval.',
 'preview_mismatch':'The preview identity or fingerprint changed. Do not confirm a different payload.',
 'permissions_changed':'Permissions changed after the preview. Retrieve current settings and prepare a fresh preview.',
 'validation_failed':'The request failed validation. Nothing in this transaction was committed.',
 'record_unavailable':'The exact owned record or revision is unavailable; do not guess an identifier.',
 'storage_rejected':'Encrypted storage rejected this request. Nothing in this transaction was committed.',
 'internal_error':'An internal execution error occurred. This transaction was rolled back; inspect the original receipt before retrying.',
 'database_failure':'Database persistence failed. This transaction was rolled back; inspect the original receipt before retrying.'}
class ConnectorError(ValueError):
    def __init__(self,code,stage):
        assert code in MESSAGES
        self.code,self.stage=code,stage
        super().__init__(MESSAGES[code])
def detail(code,stage,**extra):
    return {'code':code,'stage':stage,'message':MESSAGES[code],
            'transaction_state':'rolled_back','receipt_check_required':True,**extra}
