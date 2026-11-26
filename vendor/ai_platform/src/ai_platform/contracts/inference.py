"""Model interface exceptions; no credentials, application state or I/O.

The interactive and native-agent profiles retain their existing error shapes.
Hosts re-export these same class objects for backward-compatible exception handling.
"""


class InferenceError(RuntimeError):
    pass


class InferenceCancelled(InferenceError):
    pass


class ProviderError(InferenceError):
    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code, self.status = code, status


class MicuError(Exception):
    def __init__(self, code, message, http_status=None, request_id=None):
        super().__init__(message)
        self.code, self.message, self.http_status, self.request_id = code, message, http_status, request_id

    def as_dict(self):
        result = {'code': self.code, 'message': self.message}
        if self.http_status is not None:
            result['http_status'] = self.http_status
        if self.request_id:
            result['request_id'] = self.request_id
        return result
