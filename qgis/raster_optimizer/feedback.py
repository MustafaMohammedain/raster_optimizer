"""Adapter from the engine's feedback calls to a QgsProcessingFeedback.

The engine (shared with the desktop app) reports with two naming styles (``pushInfo`` /
``push_info``), per-file progress (``set_progress`` 0-100 for the file being written), the file
position (``set_file``), a stage text (``set_stage``) and one result row per file
(``file_result``). QGIS shows one progress bar for the whole run, so the per-file percentage is
folded into it."""

OK_STATUSES = ("OK", "SKIPPED", "SKIPPED_LARGER")


class EngineFeedback:
    def __init__(self, qgs_feedback):
        self.fb = qgs_feedback
        self.results = []          # one dict per file, as the engine reports it
        self._done = 0
        self._total = 0
        self._stage = None

    # messages
    def push_info(self, text):
        for line in str(text).splitlines() or [""]:
            self.fb.pushInfo(line)

    # progress: the engine reports 0-100 for the current file
    def set_file(self, done_count, total_count, name="", index=None):
        self._done, self._total = int(done_count or 0), int(total_count or 0)
        self._stage = None
        if self._total:
            self.fb.setProgress(100.0 * self._done / self._total)
        if name:
            self.fb.setProgressText("File {} of {}: {}".format(min(self._done + 1, self._total), self._total, name))

    def set_progress(self, pct):
        try:
            pct = max(0.0, min(100.0, float(pct)))
        except (TypeError, ValueError):
            return
        if self._total:
            self.fb.setProgress(100.0 * (self._done + pct / 100.0) / self._total)
        else:
            self.fb.setProgress(pct)

    def set_stage(self, text):
        if text != self._stage:
            self._stage = text
            self.fb.setProgressText(str(text))

    def file_result(self, row):
        self.results.append(row)
        if not isinstance(row, dict):
            return
        status = str(row.get("status", ""))
        name = row.get("name") or row.get("input") or ""
        text = "{}: {}".format(name, status)
        if status in OK_STATUSES:
            self.fb.pushInfo(text)
        else:
            self.fb.reportError(text, False)

    def is_canceled(self):
        return self.fb.isCanceled()

    # the engine's other naming style
    pushInfo = push_info
    setProgress = set_progress
    setFile = set_file
    setStage = set_stage
    fileResult = file_result
    isCanceled = is_canceled
