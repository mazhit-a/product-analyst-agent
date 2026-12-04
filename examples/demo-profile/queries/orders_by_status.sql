-- description: Order counts and amounts by status over the last N weeks
-- params: weeks:int=4
SELECT o.status, count(*) AS orders, sum(o.amount) AS amount
FROM orders o
JOIN accounts a ON a.account_id = o.account_id
WHERE {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND o.created_at >= now() - make_interval(weeks => :weeks)
GROUP BY o.status
ORDER BY orders DESC, o.status
