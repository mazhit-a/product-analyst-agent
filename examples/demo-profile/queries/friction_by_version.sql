-- description: Friction events as a share of all events, per app version
-- params: days:int=7
SELECT e.app_version,
       count(*) FILTER (WHERE e.event = 'friction') AS friction_events,
       count(*) AS events,
       round(100.0 * count(*) FILTER (WHERE e.event = 'friction') / count(*), 1) AS friction_pct
FROM events e
JOIN accounts a ON a.account_id = e.account_id
WHERE {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.app_version IS NOT NULL
  AND e.occurred_at >= now() - make_interval(days => :days)
GROUP BY e.app_version
ORDER BY e.app_version DESC
