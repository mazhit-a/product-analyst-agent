-- description: Accounts with at least one note_edited event, per week
-- params: weeks:int=4
SELECT date_trunc('week', e.occurred_at)::date AS week,
       count(DISTINCT a.account_id) AS active_accounts
FROM events e
JOIN accounts a ON a.account_id = e.account_id
WHERE e.event = 'note_edited'
  AND {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.occurred_at >= now() - make_interval(weeks => :weeks)
GROUP BY 1
ORDER BY 1
