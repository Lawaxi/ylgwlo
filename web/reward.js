(function () {
var LABELS = { ready: '领取', todo: '未完成', claimed: '已领取' };
function renderList(items) {
  var box = $('rewardList'); box.textContent = '';
  items.forEach(function (r) {
    var row = el('div', 'reward-row');
    var info = el('div', 'reward-info');
    var title = el('b');
    var coin = el('img'); coin.alt = '金币'; coin.src = '../static/primogem.webp';
    title.append(r.title + '（', coin, el('span', 'reward-amount', '+' + r.amount), '）');
    info.append(title, el('small', '', r.desc));
    var btn = el('button', '', LABELS[r.status]);
    btn.disabled = r.status !== 'ready';
    btn.onclick = function () { claim(r.type); };
    row.append(info, btn);
    box.appendChild(row);
  });
}
function applyState(d) { state = d; renderGameMenu(); renderTop(); }
function loadState() {
  return call('state?lite=1').then(function (d) {
    if (!d.ok) { if (!d.invalid) showFatal(d.error); return; }
    applyState(d);
  });
}
function loadRewards() {
  return call('rewards').then(function (d) {
    if (!d.ok) { toast(d.error || '加载失败'); return; }
    renderList(d.rewards);
  });
}
function failed() { toast('网络错误'); }
function claim(type) {
  if (busy) return; busy = true;
  $('rewardList').querySelectorAll('button').forEach(function (b) { b.disabled = true; });
  call('claim', { type: type }).then(function (d) {
    toast(d.ok ? '领取成功，获得 ' + d.gained + ' 金币' : d.error || '领取失败');
  }).catch(failed).then(function () {
    busy = false;
    loadState().catch(failed); loadRewards().catch(failed);
  });
}
hooks.apply = applyState;
hooks.setPage = function (p) {
  if (p === page) return;
  if (busy) { toast('正在处理，请稍候'); return; }
  goPage(p);
};
page = 'reward';
markNav();
loadState().catch(failed);
loadRewards().catch(failed);
// 从游戏页返回时重新判断是否可领
window.addEventListener('pageshow', function (e) { if (e.persisted) { loadState().catch(failed); loadRewards().catch(failed); } });
})();
