-- description: Server-error (5xx) counts and rate per endpoint over the last N days
-- params: days:int=7
SELECT r.endpoint,
       count(*) FILTER (WHERE r.status_code >= 500) AS failures,
       count(*) AS requests,
       round(100.0 * count(*) FILTER (WHERE r.status_code >= 500) / count(*), 1) AS failure_pct
FROM api_requests r
JOIN workspaces w ON w.id = r.workspace_id
WHERE {internal_filter}
  AND w.id::text <> ALL (CAST(:extra_internal AS text[]))
  AND r.created_at >= now() - make_interval(days => :days)
GROUP BY r.endpoint
HAVING count(*) FILTER (WHERE r.status_code >= 500) > 0
ORDER BY failures DESC, r.endpoint
