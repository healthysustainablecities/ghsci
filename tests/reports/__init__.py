"""The report PDFs against veraPDF, the reference validator for the two
standards they claim: PDF/UA-1 (ISO 14289-1, accessible) and PDF/A-2a
(ISO 19005-2, archival).

Run with ``make test-reports``. It needs Java and veraPDF, found as
``$VERAPDF`` or ``verapdf`` on PATH, and fails without them: CI's ``reports``
job installs veraPDF; locally, ``brew install verapdf``. Nothing here is
needed to install or run GHSCI.
"""
