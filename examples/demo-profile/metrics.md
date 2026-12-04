# Metrics

- **Weekly active workspaces:** workspaces with at least one note edited in the
  last 7 days. Proxy available today: `weekly_active` (accounts with a
  `note_edited` event per week).
- **Order success:** share of orders with status `paid` among all orders created
  in the window (`orders_by_status`). Money is counted from `paid` orders only.
- **Friction rate:** `friction` events as a share of all events per app version
  (`friction_by_version`). Compare versions with similar event counts only.
- **API failures:** `api_request_failed` events per endpoint and status
  (`endpoint_failures`).
- **Tracking health:** event names seen last week that stopped arriving
  (`events_stopped`); check known gaps and recent releases before calling it a
  behaviour change.
