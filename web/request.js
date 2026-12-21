(function () {
// 页面地址形如 /r/<token>/<求购id>：相对路径前缀都由这里推出，兼容反向代理带前缀的情况
var segs = location.pathname.split('/').filter(Boolean);
var reqId = segs.pop(), token = segs.pop();
var API = '../../api/' + token + '/';
var view = null, busy = false;

$('back').href = '../../w/' + token + '#market';       // 返回主页（/w/<token>），回到「市场」

function showFatal(msg) {
  $('app').hidden = true; $('modal').hidden = true; $('pModal').hidden = true;
  var f = $('fatal'); f.hidden = false;
  f.textContent = (msg || '加载失败') + '，请重新私聊机器人获取兑换链接';
}
function call(path, body) {
  var opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  return fetch(API + path, opt).then(function (r) { return r.json(); }).then(function (d) {
    if (d && d.invalid) showFatal(d.error);
    return d;
  });
}
// 回应者实收 = 求购价格 × (1 - 税率)，向下取整到一位小数（后端给钱时按同样的规则）
function taxRate() { return view && view.tax_rate !== undefined ? Number(view.tax_rate) : 4; }
function netPrice(p) {
  var t = Math.round(parseFloat(p) * 10);
  return (Math.floor(t * (100 - taxRate()) / 100 + 1e-9) / 10).toFixed(1);
}
function coinPrice(v) {
  var s = el('span');
  var c = el('img', 'coin'); c.alt = ''; c.src = '../../static/primogem.webp';
  s.appendChild(c); s.appendChild(document.createTextNode(v));
  return s;
}

// 卡片：与主页相同的样式；sense 为 null 表示求购的（未拥有）卡，灰色边框
function makeCard(req, sense, pick) {
  var hi = sense !== null && sense >= view.threshold;
  var d = el('div', 'c' + (req.card_type === 1 ? ' sq' : '') + (hi ? ' hi' : '') + (pick ? ' pick' : ''));
  var ph = el('div', 'ph');
  var img = el('img'); img.alt = ''; img.setAttribute('referrerpolicy', 'no-referrer');
  img.onerror = function () { img.onerror = null; img.src = DEFAULT_AVATAR; };
  img.src = (req.card_type === 1 ? req.img : '../../img/' + encodeURIComponent(req.wife_id)) || DEFAULT_AVATAR;
  ph.appendChild(img);
  var meta = el('div', 'meta');
  meta.appendChild(el('div', 'n', req.name));
  if (sense !== null) meta.appendChild(el('div', 's', '情愫 ' + sense + '%'));
  d.appendChild(ph); d.appendChild(meta);
  return d;
}

function act(action, body, okMsg) {
  if (busy) return;
  busy = true;
  return call(action, body).then(function (d) {
    busy = false;
    if (d.ok) toast(okMsg); else toast(d.error || '操作失败');
    load();
  }).catch(function () { busy = false; toast('网络错误'); });
}

function render() {
  var r = view.request, open = r.status === 'open';
  $('card').textContent = ''; $('card').appendChild(makeCard(r, null, false));
  $('who').textContent = r.mine ? '您的求购' : r.user;
  $('who').className = 'val' + (r.mine ? ' mine' : ''); $('who').title = r.mine ? '' : r.user;
  $('price').textContent = ''; $('price').appendChild(coinPrice(r.price));
  $('net').textContent = ''; $('net').appendChild(coinPrice(netPrice(r.price)));
  $('respond').hidden = !(open && !r.mine);
  $('cancelReq').hidden = !(open && r.mine);
  $('editPrice').hidden = !(open && r.mine);
  $('notice').hidden = open;
  $('notice').textContent = r.status === 'done' ? '该求购已完成' : '该求购已取消';
  $('listPanel').hidden = !open;

  var list = $('list'); list.textContent = '';
  view.responses.forEach(function (x) {
    var it = el('div', 'item');
    var cw = el('div', 'card'); cw.appendChild(makeCard(r, x.sense, false));
    var who = el('div', 'who');
    who.appendChild(el('div', 'u' + (x.mine ? ' mine' : ''), x.mine ? '您的回应' : x.user));
    who.appendChild(el('div', 'sub', '情愫 ' + x.sense + '%'));
    var btns = el('div', 'btns');
    if (r.mine) {                                  // 只有求购者看得到「同意 / 拒绝」
      var ok = el('button', 'small green', '同意');
      ok.onclick = function () {
        if (confirm('同意后，回应者将获得 ' + netPrice(r.price) + ' 金币（您预付的 ' + r.price + ' 金币扣除 ' + taxRate() + '% 的税），并换取这张情愫 ' + x.sense + '% 的「' + r.name + '」，确认吗？'))
          act('accept', { id: x.id }, '已同意，卡牌已加入背包');
      };
      var no = el('button', 'small red', '拒绝');
      no.onclick = function () { if (confirm('确认拒绝这条回应？')) act('reject', { id: x.id }, '已拒绝'); };
      btns.appendChild(ok); btns.appendChild(no);
    } else if (x.mine) {                           // 回应者可以取消自己的回应
      var cancel = el('button', 'small ghost', '取消回应');
      cancel.onclick = function () { if (confirm('确认取消这条回应？卡牌会放回您的背包。')) act('cancel_response', { id: x.id }, '已取消回应'); };
      btns.appendChild(cancel);
    }
    it.appendChild(cw); it.appendChild(who); it.appendChild(btns);
    list.appendChild(it);
  });
  $('empty').hidden = view.responses.length > 0;
}

function load() {
  return call('request?id=' + encodeURIComponent(reqId)).then(function (d) {
    if (!d.ok) { if (!d.invalid) showFatal(d.error); return; }
    view = d; render();
  }).catch(function () { toast('网络错误'); });
}

// 回应：检验自己是否有这张卡，有则弹出提示框，按情愫从高到低展示自己的同 id 卡
$('respond').onclick = function () {
  if (busy || !view) return;
  call('request_cards?id=' + encodeURIComponent(reqId)).then(function (d) {
    if (!d.ok) { toast(d.error || '加载失败'); return; }
    if (!d.cards.length) { toast('您没有这张卡'); return; }
    var grid = $('mgrid'); grid.textContent = '';
    d.cards.forEach(function (c) {
      var card = makeCard(d.request, c.sense, true);
      card.onclick = function () {
        if (!confirm('确认用这张情愫 ' + c.sense + '% 的卡牌回应吗？回应期间这张卡会从您的背包中暂时取出。')) return;
        $('modal').hidden = true;
        act('respond', { id: Number(reqId), record_id: c.id }, '已回应，等待求购者确认');
      };
      grid.appendChild(card);
    });
    $('modal').hidden = false;
  }).catch(function () { toast('网络错误'); });
};
$('mClose').onclick = function () { $('modal').hidden = true; };

// 修改价格：求购者在这里改自己的求购价格（后端按差额补扣 / 退还；有待处理的回应时只能提高价格）
function tenths(v) { return Math.round(parseFloat(v) * 10); }
function closePrice() { $('pModal').hidden = true; }
function submitPrice() {
  var v = $('pInput').value.trim();
  if (!/^\d+(\.\d)?$/.test(v) || parseFloat(v) <= 0) { toast('请输入大于 0 的价格，最多一位小数'); return; }
  if (tenths(v) === tenths(view.request.price)) { toast('价格没有变化'); return; }
  closePrice();
  act('reprice_request', { id: Number(reqId), price: v }, '价格已修改');
}
$('editPrice').onclick = function () {
  if (!view) return;
  $('pInput').value = view.request.price; $('pModal').hidden = false;
  if ($('pInput').focus) $('pInput').focus();
};
$('pCancel').onclick = closePrice;
$('pOk').onclick = submitPrice;
$('pInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPrice(); });
$('pModal').addEventListener('click', function (e) { if (e.target === $('pModal')) closePrice(); });
$('cancelReq').onclick = function () {
  if (confirm('确认取消这条求购？所有回应都会被退回，预付的金币也会退还给您。')) act('cancel_request', { id: Number(reqId) }, '已取消求购');
};

load();
})();
