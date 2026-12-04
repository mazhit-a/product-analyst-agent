-- description: Order counts by status over the last N weeks
-- params: weeks:int=4
SELECT o.status, count(*) AS orders
FROM orders o
JOIN workspaces w ON w.id = o.workspace_id
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
  AND o.created_at >= now() - make_interval(weeks => :weeks)
GROUP BY o.status
ORDER BY orders DESC, o.status
