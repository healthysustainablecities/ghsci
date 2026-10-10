-- The language each user chose for the app (ghsci.i18n.languages).
--
-- Additive, as every change to this series must be (see 0004): one nullable
-- column. NULL means the user has not chosen, so the app follows the browser's
-- languages; that is also the honest value for every row created before this.
--
-- No CHECK, deliberately: the set of languages grows in Python
-- (ghsci/i18n/languages.json), and a CHECK on an applied migration is the one
-- thing this series cannot widen later. The API accepts only offered tags.
ALTER TABLE auth_user ADD COLUMN ui_language TEXT;
