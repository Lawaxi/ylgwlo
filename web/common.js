/* 卡牌页与游戏页共用：请求、提示、账号栏、导航菜单、兑换抽奖 */
var token = location.pathname.split('/').filter(Boolean).pop();
var DEFAULT_AVATAR = 'data:image/svg+xml;utf8,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400"><rect width="300" height="400" fill="#d9dce3"/>' +
  '<circle cx="150" cy="150" r="58" fill="#aeb4c1"/><path d="M40 400c0-82 49-132 110-132s110 50 110 132z" fill="#aeb4c1"/></svg>');
var $ = function (id) { return document.getElementById(id); };
function toast(msg) {
  var t = $('toast'); t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.classList.remove('on'); }, 2200);
}
function call(path, body, signal) {
  var opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  if (signal) opt.signal = signal;
  return fetch('../api/' + token + '/' + path, opt).then(function (r) { return r.json(); }).then(function (d) {
    if (d && d.invalid) showFatal(d.error);          // 链接失效（例如机器人重启后）：显示提示卡片
    return d;
  });
}
function showFatal(msg) {
  $('app').hidden = true;
  if ($('dock')) $('dock').hidden = true;
  var f = $('fatal'); f.hidden = false;
  f.textContent = (msg || '加载失败') + '，请重新私聊机器人获取兑换链接';
}
function el(tag, cls, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
var navItems = $('navList').querySelectorAll('[data-page]');
var page = null, state = null, busy = false, toastTimer = null;
// 各页面在这里挂自己的逻辑
var hooks = { pending: function () { return false; }, top: function () {}, apply: function () {}, setPage: function () {} };
function renderSwitch(id, right) {
  var bar = $(id), buttons = bar.querySelectorAll('button');
  bar.classList.toggle('right', right);
  buttons[0].setAttribute('aria-pressed', String(!right));
  buttons[1].setAttribute('aria-pressed', String(right));
}
function renderTop() {
  $('uid').textContent = state.nick; $('uid').title = state.nick;
  $('coins').textContent = state.coins;
  $('entries').textContent = state.entries;
  $('cost').textContent = state.entry_cost;
  $('exch').disabled = busy || hooks.pending() || parseFloat(state.coins) < state.entry_cost;
  hooks.top();
}
// 按服务器返回的游戏列表显示菜单里的游戏项
function renderGameMenu() {
  var available = (state.games || []).map(function (game) { return game.key; });
  var anyGame = false;
  $('gameMenu').querySelectorAll('[data-page]').forEach(function (item) {
    item.hidden = !available.includes(item.dataset.page);
    if (!item.hidden) anyGame = true;
  });
  $('gameMenu').hidden = $('gameDivider').hidden = !anyGame;
}
function markNav() {
  navItems.forEach(function (item) {
    if (item.dataset.page !== page) { item.removeAttribute('aria-current'); return; }
    if (!item.hasAttribute('aria-current')) {
      item.setAttribute('aria-current', 'page');
      $('pageTitle').textContent = item.textContent;
      $('pageTitle').prepend(item.querySelector('.icon').cloneNode(true));
    }
  });
}
function setNavOpen(open) {
  $('navToggle').setAttribute('aria-expanded', String(open));
  $('navShade').hidden = $('navList').hidden = !open;
}
function closeNav() {
  setNavOpen(false);
  $('navToggle').focus({ preventScroll: true });
}
$('navToggle').onclick = function () { setNavOpen($('navList').hidden); };
$('navShade').onclick = closeNav;
navItems.forEach(function (item) {
  item.onclick = function () { closeNav(); hooks.setPage(item.dataset.page); };
});
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape' && !$('navList').hidden) closeNav();
});
document.addEventListener('focusin', function (e) {
  if (!$('navList').hidden && !$('nav').contains(e.target)) setNavOpen(false);
});
$('exch').onclick = function () {
  if (busy) return; busy = true; renderTop();
  call('entry', {}).then(function (d) {
    busy = false;
    if (d.ok) { hooks.apply(d); toast('兑换成功，抽奖次数 +1'); } else { renderTop(); toast(d.error || '兑换失败'); }
  }).catch(function () { busy = false; renderTop(); toast('网络错误'); });
};
// 部分 WebKit 内核仍会把双指手势交给页面处理。
document.addEventListener('gesturestart', function (e) { e.preventDefault(); }, { passive: false });
