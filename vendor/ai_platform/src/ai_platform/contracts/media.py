"""Media job errors; same class identities are re-exported by applications."""

class MediaError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class AmbiguousSubmission(MediaError):
    def __init__(self, message="绘图提交结果尚未确认；保留任务编号，不会重复提交。"):
        super().__init__("submission_unknown", message)


