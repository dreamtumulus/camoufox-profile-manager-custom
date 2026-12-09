'use strict';
const $ = id => document.getElementById(id);
const labels = {unset:'未设置',over:'超额',full:'已满',ok:'正常',unknown:'未导入到期日',soon:'即将到期',expired:'已到期'};
let timer;
async function api(path, data) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(path, {method:data === undefined?'GET':'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store', signal:controller.signal,
      headers:data === undefined?{}:{'Content-Type':'application/json'}, body:data === undefined?undefined:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'request_failed');
    return result;
  } finally { clearTimeout(timeout); }
}
function row(target, values, warning) {
  const tr = document.createElement('tr');
  if (warning) tr.className = 'warn';
  for (const value of values) { const td = document.createElement('td'); td.textContent = String(value ?? '—'); tr.append(td); }
  target.append(tr);
}
function cap(c) { return c.limit === null?'未设置':`${c.limit} / ${c.remaining} / ${labels[c.status]}`; }
function settingsValue(s) {
  $('notify').value = s.notify_days;
  $('endpoint-limit').value = s.endpoint_limit ?? '';
  $('ip-limit').value = s.ip_limit ?? '';
}
let initial = true;
let refreshing = false;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  clearTimeout(timer);
  $('refresh').disabled = true;
  try {
    const s = await api('/api/proxies/summary');
    if (initial) { settingsValue(s.settings); initial = false; }
    $('state').className = '';
    $('state').textContent = `核对成功 · ${new Date(s.checked_at).toLocaleString()}（本机时区）`;
    $('summary').textContent = `「${s.group_filter}」身份 ${s.identity_count} · 空代理 ${s.empty_proxy_count} · 同 IP / host ${s.hosts.length} · 端点 ${s.endpoints.length}`;
    $('hosts').replaceChildren(); $('endpoints').replaceChildren();
    for (const h of s.hosts) row($('hosts'), [h.host,h.ports.join(', '),h.occupied,cap(h.capacity),h.groups.join('、')], ['over','full'].includes(h.capacity.status));
    for (const p of s.endpoints) row($('endpoints'), [p.host_port,p.protocol,p.occupied,cap(p.capacity),p.expires_at?new Date(p.expires_at).toLocaleString():'—',labels[p.expiry_status],`${p.groups.join('、')} ${p.note}`], ['expired','soon'].includes(p.expiry_status)||['over','full'].includes(p.capacity.status));
  } catch (_) {
    $('state').className = 'warn'; $('state').textContent = '读取失败：统计不可用，未展示不完整或过期占用；请检查本机数据后刷新。';
    $('summary').textContent = ''; $('hosts').replaceChildren(); $('endpoints').replaceChildren();
  } finally { refreshing = false; $('refresh').disabled = false; timer = setTimeout(refresh,15000); }
}
async function action(fn) {
  $('action').textContent = '正在处理…';
  try { await fn(); $('action').textContent = '已保存，仅更新库存或预警设置，身份代理未改。'; await refresh(); }
  catch (e) { $('action').textContent = `未保存（${e.message}）。请检查格式；不要填写账密。`; }
}
$('refresh').addEventListener('click', refresh);
$('settings').addEventListener('submit', event => { event.preventDefault(); action(async () => {
  const s = {notify_days:Number($('notify').value), endpoint_limit:$('endpoint-limit').value===''?null:Number($('endpoint-limit').value), ip_limit:$('ip-limit').value===''?null:Number($('ip-limit').value)};
  const result = await api('/api/proxies/settings',s); settingsValue(result.settings);
}); });
$('single').addEventListener('submit', event => { event.preventDefault(); action(async () => {
  await api('/api/proxies/inventory', {items:[{host:$('host').value.trim(),port:Number($('port').value),expires_at:new Date($('expires').value).toISOString(),protocol:$('protocol').value,note:$('note').value}]});
  $('single').reset();
}); });
$('import').addEventListener('click', () => action(async () => {
  // Do not surface browser JSON parse errors, which may quote pasted content.
  let data; try { data = JSON.parse($('bulk').value); } catch (_) { throw new Error('invalid_json'); }
  await api('/api/proxies/inventory',data); $('bulk').value = '';
}));
refresh();
