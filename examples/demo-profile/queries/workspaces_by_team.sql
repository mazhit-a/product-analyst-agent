-- description: Number of workspaces per team
-- sensitive: workspaces
SELECT w.team_id AS team, count(*) AS workspaces
FROM workspaces w
JOIN accounts a ON a.account_id = w.owner_account_id
WHERE {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
GROUP BY w.team_id
ORDER BY w.team_id
