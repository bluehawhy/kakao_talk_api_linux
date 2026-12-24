# UIA-only OCR execution policy

All HTTP operations and deferred tab-job worker threads run in UIA-only
mode; managed production containers independently enforce the same mode.
Private legacy OCR helpers are retained solely for offline regression
fixtures. Their engine entry points reject managed/automated execution
before capture, subprocess invocation or installer click dispatch.

The old OCR capture, OCR click, visual search review, OCR reviewed-history
save, OCR scrolling-history synchronization and OCR-driven installer
actions return `uia_only_ocr_disabled` (HTTP 409 after authentication)
when requested. Existing stored history remains queryable; the legacy
notice collectors are paused, not reported as successful collection.
Structural popup diagnostics and archive retention still run. No notice
text is guessed and no database is cleared. Installation itself is not
faked as complete: if a dialog requires OCR, automatic advance is paused
until manual interaction or a verified UIA implementation is available.
