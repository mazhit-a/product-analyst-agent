-- description: Event names seen in the prior 7 days that have not appeared in the last N hours
-- params: hours:int=24
SELECT e.name,
       max(e.created_at) AS last_seen,
       count(*) AS events_prior_week
FROM ui_events e
JOIN workspaces w ON w.id = e.workspace_id
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.created_at >= now() - interval '7 days'
GROUP BY e.name
HAVING max(e.created_at) < now() - make_interval(hours => :hours)
ORDER BY last_seen
