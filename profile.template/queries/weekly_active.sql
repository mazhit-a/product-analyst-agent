-- description: Accounts with at least one event per week over the last N weeks
-- params: weeks:int=8
-- Placeholder: adapt to the views in your schema. {internal_filter} is replaced by
-- profile.toml [db] internal_filter; :extra_internal holds extra_internal_ids.
SELECT date_trunc('week', e.occurred_at) AS week,
       count(DISTINCT e.account_id) AS active_accounts
FROM events e
JOIN accounts a ON a.account_id = e.account_id
WHERE {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND e.occurred_at >= now() - make_interval(weeks => :weeks)
GROUP BY 1
ORDER BY 1
