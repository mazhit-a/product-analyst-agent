-- description: Number of workspaces per team
-- sensitive: workspaces
SELECT w.team, count(*) AS workspaces
FROM workspaces w
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
GROUP BY w.team
ORDER BY w.team
