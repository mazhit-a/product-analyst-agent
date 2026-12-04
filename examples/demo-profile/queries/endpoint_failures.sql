-- description: Failed API requests per endpoint and status over the last N days
-- params: days:int=7
SELECT e.properties->>'endpoint' AS endpoint,
       e.properties->>'status' AS status,
       count(*) AS failures
FROM events e
JOIN accounts a ON a.account_id = e.account_id
WHERE e.event = 'api_request_failed'
  AND {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.occurred_at >= now() - make_interval(days => :days)
GROUP BY 1, 2
ORDER BY failures DESC, endpoint
