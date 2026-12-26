// n8n Code node, Run Once for All Items. Authenticate upstream first.
// Give each source and project a separate workflow with a fixed source.
const source = 'sentry';
const events = [];
for (const item of $input.all()) {
  const body = item.json.body ?? item.json;
  const add = id => {
    if (id == null || !/^[a-zA-Z0-9_.:-]{1,128}$/.test(String(id))) {
      throw new Error('Missing incident identifier');
    }
    events.push({json: {source, fingerprint: String(id)}});
  };
  if (source === 'sentry' && ['created', 'regression'].includes(body.action)) {
    add(body.data?.issue?.id);
  } else if (source === 'grafana') {
    for (const alert of body.alerts ?? []) {
      if (alert.status === 'firing') add(alert.fingerprint);
    }
  } else if (source === 'kuma' && body.heartbeat?.status === 0) {
    add(body.monitor?.id ?? body.heartbeat.monitorID);
  }
}
return events;
