/* 卡牌页与游戏页共用：请求、提示、账号栏、导航菜单、兑换抽奖 */
var token = location.pathname.split('/').filter(Boolean).pop();
// 账号栏、菜单、图标只在这里写一份，插到各页面里
$('app').insertAdjacentHTML('afterbegin', `
  <svg width="0" height="0" style="position:absolute" aria-hidden="true" xmlns="http://www.w3.org/2000/svg">
    <defs>
      <g id="iconCards"><rect x="7" y="3" width="13" height="17" rx="2"/><path d="M4 6 2.5 18a2 2 0 0 0 1.8 2.2L12 22M13.5 7.5l3 4-3 4-3-4z"/></g>
      <g id="iconSense"><path d="M12 21C9 18.7 2 13.6 2 8a5.4 5.4 0 0 1 10-2.6A5.4 5.4 0 0 1 22 8c0 5.6-7 10.7-10 13Z"/><path d="M5.6 11.5H9L11 8l2.3 6.2 1.8-3.4H18"/></g>
      <g id="iconKeno"><rect x="2.5" y="2.5" width="19" height="19" rx="4"/><path d="m6 7.6 1.5 1.5 3-3M14 8h3M7 15h2m4 .5 1.5 1.5 3.5-4"/></g>
      <g id="iconHiLo"><path d="M8.5 18.5 6 19.2a2 2 0 0 1-2.4-1.5L1.4 6.8a2 2 0 0 1 1.5-2.4l7.3-1.6A2 2 0 0 1 12.6 4l.4 1.4"/><g transform="rotate(10 15 13)"><rect x="8.8" y="5.3" width="12.6" height="16.5" rx="2"/><path fill="currentColor" stroke="none" d="m15.1 8.5 3.7 5-3.7 5-3.7-5z"/></g></g>
      <g id="iconReward"><path d="M3 8h18v4H3zM5 12v9h14v-9M12 8v13M12 8S10 3 7.5 4 8 8 12 8Zm0 0s2-5 4.5-4-.5 4-4.5 4Z"/></g>
      <g id="iconMarket"><path d="M4 11v9h16v-9M2 8l2-5h16l2 5a3.33 3.33 0 0 1-6.67 0 3.33 3.33 0 0 1-6.66 0A3.33 3.33 0 0 1 2 8ZM9 20v-6h6v6"/></g>
      <g id="iconGroup"><path d="M6 3h12v5a6 6 0 0 1-12 0zM6 5H2v1a6 6 0 0 0 5 6m11-7h4v1a6 6 0 0 1-5 6M12 14v5m-5 2h10m-8 0 1-2h4l1 2"/></g>
      <g id="lockBody"><rect x="4" y="10" width="16" height="11" rx="2.5"/><path d="M12 14.5v2"/></g>
      <g id="iconLocked"><use href="#lockBody"/><path d="M7.5 10V7a4.5 4.5 0 0 1 9 0v3"/></g>
      <g id="iconUnlocked"><use href="#lockBody" x="-1.5"/><path d="M13.5 10V6.5a4 4 0 0 1 8 0V8"/></g>
    </defs>
  </svg>
  <template id="lockTemplate">
    <svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use/></svg>
  </template>
  <header class="top">
    <div class="account">
      <div class="account-line">
        <div class="uid"><small>账号</small><span id="uid">-</span></div>
        <div class="balances">
          <div class="stat" title="金币"><img src="../static/primogem.webp" alt="金币"><span id="coins">-</span></div>
          <div class="stat" title="抽奖次数"><img src="../static/fate.webp" alt="抽奖次数"><span id="entries">-</span></div>
        </div>
      </div>
      <div id="cooldown" role="timer">同步中…</div>
    </div>
    <button id="exch" class="exch" title="兑换 1 次抽奖" disabled>
      <span>兑换 1 次<span class="extra">抽奖</span></span><img src="../static/primogem.webp" alt="金币"><span id="cost">20</span>
    </button>
    <nav class="nav" id="nav" aria-label="页面切换">
      <div class="nav-shade" id="navShade" hidden></div>
      <button class="nav-toggle" id="navToggle" aria-label="切换页面" aria-expanded="false" aria-controls="navList">
        <svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
          <path class="open-icon" d="M4 6h16M4 12h16M4 18h11"/>
          <path class="close-icon" d="m6 6 12 12M18 6 6 18"/>
        </svg>
      </button>
      <div class="nav-list" id="navList" hidden>
        <div role="group" aria-labelledby="navCards">
          <div class="nav-heading" id="navCards">卡牌</div>
          <button data-page="48"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconCards"/></svg>48</button>
          <button data-page="idol"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconCards"/></svg>地偶</button>
          <button data-page="market"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconMarket"/></svg>市场</button>
          <button data-page="group"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconGroup"/></svg>群排名</button>
        </div>
        <hr id="gameDivider" hidden>
        <div id="gameMenu" role="group" aria-labelledby="navGames" hidden>
          <div class="nav-heading" id="navGames">游戏</div>
          <button data-page="sense"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconSense"/></svg>猜情愫</button>
          <button data-page="keno"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconKeno"/></svg>猜卡面（Keno）</button>
          <button data-page="hilo"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconHiLo"/></svg>Hi-Lo</button>
        </div>
        <hr>
        <div role="group" aria-labelledby="navRewards">
          <div class="nav-heading" id="navRewards">奖励</div>
          <button data-page="reward"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#iconReward"/></svg>奖励</button>
        </div>
      </div>
    </nav>
  </header>
`);
$('app').insertAdjacentHTML('afterend', '<div class="wrap"><div id="fatal" class="fatal" hidden></div></div>');
document.body.insertAdjacentHTML('beforeend', '<div id="toast" class="toast"></div>');
// 跳到别的页面：卡牌 /w，游戏 /g，奖励 /reward
function goPage(p) {
  if (p === 'reward') location.href = '../reward/' + token;
  else if (['sense', 'keno', 'hilo'].indexOf(p) >= 0) location.href = '../g/' + token + '#' + p;
  else location.href = '../w/' + token + (p === '48' ? '' : '#' + p);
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
  closeAccount();
  $('app').hidden = true;
  if ($('dock')) $('dock').hidden = true;
  var f = $('fatal'); f.hidden = false;
  f.textContent = (msg || '加载失败') + '，请重新私聊机器人获取兑换链接';
}
var navItems = $('navList').querySelectorAll('[data-page]');
var page = null, state = null, busy = false;
// 各页面在这里挂自己的逻辑
var hooks = { pending: function () { return false; }, top: function () {}, apply: function () {}, setPage: function () {} };
// 一条 SSE 连接同步金币、次数和冷却。切换卡池只切换显示，不重复建立连接。
var accountSource = null, accountRetry = null, cooldownTimer = null;
var accountDraws = null, clockOffset = 0, accountPaused = false;
function renderCooldown() {
  clearTimeout(cooldownTimer);
  if (!accountDraws) return;
  var idol = page === 'idol' || (page === 'sense' && $('senseSwitch').classList.contains('right'));
  var draw = accountDraws[idol && 'idol' in accountDraws ? 'idol' : '48'];
  var label = $('cooldown');
  if (!draw) { label.textContent = '冷却时间暂不可用'; return; }
  var ms = draw.until * 1000 - (Date.now() + clockOffset);
  if (ms <= 0) { label.textContent = '现在可以更换老婆了'; return; }
  var sec = Math.ceil(ms / 1000);
  label.textContent = Math.floor(sec / 3600) + '小时' + Math.floor(sec / 60) % 60 + '分钟' +
    sec % 60 + '秒后' + (draw.reset ? '重置' : '可更换');
  // 依据服务端截止时间重算，切回后台标签页时不会积累误差。
  cooldownTimer = setTimeout(renderCooldown, (ms - 1) % 1000 + 10);
}
function closeAccount() {
  clearTimeout(accountRetry);
  clearTimeout(cooldownTimer);
  if (accountSource) accountSource.close();
  accountSource = accountRetry = null;
}
function connectAccount() {
  if (!state || accountPaused || $('app').hidden || accountSource || accountRetry) return;
  if (!window.EventSource) { $('cooldown').textContent = '浏览器不支持实时同步'; return; }
  var source = accountSource = new EventSource('../api/' + token + '/account');
  source.onmessage = function (event) {
    if (source !== accountSource) return;
    var data = JSON.parse(event.data);
    if (data.invalid) { showFatal(data.error); return; }
    clockOffset = data.server_ms - Date.now();
    accountDraws = data.draws;
    renderCooldown();
    if (state.coins !== data.coins || state.entries !== data.entries) {
      state.coins = data.coins;
      state.entries = data.entries;
      renderTop();   // 只更新账号和相关按钮，不重绘背包或清空选择
    }
  };
  source.onerror = function () {
    if (source !== accountSource) return;
    // 普通掉线由 EventSource 自动重连，代理返回错误状态时才需要手动重建。
    if (source.readyState === EventSource.CLOSED) {
      accountSource = null;
      accountRetry = setTimeout(function () { accountRetry = null; connectAccount(); }, 5000);
    }
  };
}
window.addEventListener('pagehide', function () { accountPaused = true; closeAccount(); });
window.addEventListener('pageshow', function () {
  accountPaused = false;
  renderCooldown(); connectAccount();
});
document.addEventListener('visibilitychange', function () {
  if (!document.hidden && !accountPaused) { renderCooldown(); connectAccount(); }
});
function renderSwitch(id, right) {
  var bar = $(id), buttons = bar.querySelectorAll('button');
  bar.classList.toggle('right', right);
  buttons[0].setAttribute('aria-pressed', String(!right));
  buttons[1].setAttribute('aria-pressed', String(right));
  if (id === 'senseSwitch') renderCooldown();
}
function renderTop() {
  $('uid').textContent = state.nick; $('uid').title = state.nick;
  $('coins').textContent = state.coins;
  $('entries').textContent = state.entries;
  $('cost').textContent = state.entry_cost;
  $('exch').disabled = busy || hooks.pending() || parseFloat(state.coins) < state.entry_cost;
  hooks.top();
  connectAccount();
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
  renderCooldown();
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
