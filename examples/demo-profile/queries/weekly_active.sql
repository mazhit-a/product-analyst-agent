-- description: Workspaces with at least one note edited, per week
-- params: weeks:int=4
SELECT date_trunc('week', n.edited_at)::date AS week,
       count(DISTINCT w.id) AS active_workspaces
FROM notes n
JOIN workspaces w ON w.id = n.workspace_id
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
  AND n.edited_at >= now() - make_interval(weeks => :weeks)
GROUP BY 1
ORDER BY 1
