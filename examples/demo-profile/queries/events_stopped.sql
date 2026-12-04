-- description: Event names seen in the prior 7 days that have not appeared in the last N hours
-- params: hours:int=24
SELECT e.event,
       max(e.occurred_at) AS last_seen,
       count(*) AS events_prior_week
FROM events e
JOIN accounts a ON a.account_id = e.account_id
WHERE {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.occurred_at >= now() - interval '7 days'
GROUP BY e.event
HAVING max(e.occurred_at) < now() - make_interval(hours => :hours)
ORDER BY last_seen
