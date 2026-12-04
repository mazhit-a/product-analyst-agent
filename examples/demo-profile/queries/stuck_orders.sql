-- description: Unfulfilled orders in a given status that are older than N hours
-- params: hours:int=48, status:str=new
SELECT o.status,
       count(*) AS stuck_orders,
       round(extract(epoch FROM now() - min(o.created_at)) / 3600) AS oldest_hours
FROM orders o
JOIN accounts a ON a.account_id = o.account_id
WHERE o.status = :status
  AND o.fulfilled_at IS NULL
  AND {internal_filter}
  AND a.account_id::text <> ALL (CAST(:extra_internal AS text[]))
  AND o.created_at < now() - make_interval(hours => :hours)
GROUP BY o.status
