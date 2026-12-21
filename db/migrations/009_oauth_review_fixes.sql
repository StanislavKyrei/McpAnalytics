-- P13 review fixes (docs/architecture/oauth.md «Write limits», «Tokens»).

-- Writes a call counts against state.write_limits (calllog._writes; 0 = a read or a call
-- refused whole). NULL on older rows: they no longer count.
ALTER TABLE tool_calls ADD COLUMN writes int;

-- The subject that logged in for this pending row (set with login_ok_at); its code and
-- tokens carry it.
ALTER TABLE oauth_authz_requests ADD COLUMN subject text;
