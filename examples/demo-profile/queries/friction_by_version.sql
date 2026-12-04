-- description: Friction events as a share of all UI events, per app version
-- params: days:int=7
SELECT e.app_version,
       count(*) FILTER (WHERE e.kind = 'friction') AS friction_events,
       count(*) AS events,
       round(100.0 * count(*) FILTER (WHERE e.kind = 'friction') / count(*), 1) AS friction_pct
FROM ui_events e
JOIN workspaces w ON w.id = e.workspace_id
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.created_at >= now() - make_interval(days => :days)
GROUP BY e.app_version
ORDER BY e.app_version DESC
