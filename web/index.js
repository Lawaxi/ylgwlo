(function () {
var CARD_PAGES = ['48', 'idol', 'market', 'group'];
var mode = 'bag';                                 // 背包 / 图鉴：全局一个，切换 48 / 地偶页签时不变（bag 背包 / book 图鉴）
var idolBagSort = 'sense';                        // 地偶背包：sense 情愫排序 / member 成员排序
var sub48 = 'period';                             // 48 图鉴的分类方式：'period' 按期数 / 'team' 按团
var books = { '48': null, 'idol': null };         // 图鉴数据（/star48、/idol），用到时才加载
var recs = { '48': {}, 'idol': {} };              // 记录id -> 卡牌对象（情愫 / 锁定状态）
var ui = {                                        // 图鉴里展开的城市 / 团
  '48': { openKey: null, openRegions: new Set() },
  'idol': { openKey: null, openRegions: new Set() }
};
var idolIdx = {};                                 // 地偶 成员id -> 成员（地偶背包显示名字/头像用）
var groupGrid = null;                             // 当前展开团的卡片容器（就地展开在该团标签之后）
var cardMeta = {};                                // 'kind:记录id' -> {wid, name}：已有卡牌对应的成员，用于单选时求购
var ghostSel = null;                              // 图鉴里选中的一张未收集的卡 {kind, wid, name}，只能选一张，用于求购
var groupData = null;                             // 群排名数据（用到时才加载）
var groupKind = '48';                             // 群排名当前显示：'48' | 'idol'
var market = null;                                // 市场数据（用到时才加载）
var query = '';                                   // 图鉴搜索词（非空时显示所有匹配的卡牌，隐藏分类标签）
var SEARCH_LIMIT = 200;
var selected = new Set();                         // 当前页已选中的记录id（切换页 / 模式时清空）
function threshold() { return state ? state.threshold : 80; }
function square() { return page === 'idol'; }       // 地偶 1:1，48 3:4
function memberImg(m) { return page === 'idol' ? m.img : '../img/' + encodeURIComponent(m.id); }
function gainOf() {
  var m = recs[page], total = 0;
  selected.forEach(function (id) { total += (m[id] ? m[id].sense : 0); });
  return (total / 10).toFixed(1);
}
// 求购目标：单张选中的已有卡牌，取它对应的成员；选中多张则没有
function syncRequestTarget() {
  if (selected.size !== 1) { ghostSel = null; return; }
  var m = cardMeta[page + ':' + Array.from(selected)[0]];
  ghostSel = m ? { kind: page, wid: m.wid, name: m.name } : null;
}
function toggle(id) {
  if (selected.has(id)) selected.delete(id); else selected.add(id);   // 同时会取代原来选中的未收集卡牌
  syncRequestTarget();
  renderBody(); renderDock();
}
function toggleGhost(opt) {
  if (selected.size > 0) return;                    // 已选中已有卡牌时，未收集的卡不能选
  if (ghostSel && ghostSel.kind === opt.kind && ghostSel.wid === opt.wid) ghostSel = null;
  else ghostSel = { kind: opt.kind, wid: opt.wid, name: opt.name };   // 只能选一张
  renderBody(); renderDock();
}

/* ---------- 数据索引 ---------- */
function reindex(kind) {
  var m = {};
  if (kind === '48' && state) state.cards.forEach(function (c) { m[c.id] = c; });
  var b = books[kind];
  if (b && b.cards) Object.keys(b.cards).forEach(function (w) { b.cards[w].forEach(function (c) { m[c.id] = c; }); });
  recs[kind] = m;
  if (page === kind) {
    var before = selected.size;
    selected.forEach(function (id) { if (!(id in m) || m[id].locked === 2) selected.delete(id); });
    if (selected.size !== before) syncRequestTarget();
  }
}
function indexIdol() {
  idolIdx = {};
  var b = books.idol;
  if (!b || !b.regions) return;
  b.regions.forEach(function (rg, ri) {
    rg.groups.forEach(function (g) {
      g.members.forEach(function (m) {
        idolIdx[m.id] = { name: m.name, img: m.img, region: rg.name || '未分类', regionIndex: ri };
      });
    });
  });
}
function setLockedLocal(kind, id, val) {
  if (kind === '48' && state) state.cards.forEach(function (c) { if (c.id === id) c.locked = val; });
  var b = books[kind];
  if (b && b.cards) Object.keys(b.cards).forEach(function (w) { b.cards[w].forEach(function (c) { if (c.id === id) c.locked = val; }); });
}

/* ---------- 通用卡片 ---------- */
// 卡牌详情页 /d/<token>/<type>/<id>：type 0=48、1=地偶，id 为成员 id
function openDetail(kind, wid) {
  location.href = '../d/' + token + '/' + (kind === 'idol' ? 1 : 0) + '/' + encodeURIComponent(wid);
}
// 长按卡片进入详情页；长按触发后吞掉随后的那次点击，避免同时选中卡牌
function bindLongPress(d, kind, wid) {
  var timer = null, fired = false;
  function start() { fired = false; clearTimeout(timer); timer = setTimeout(function () { fired = true; openDetail(kind, wid); }, 500); }
  function cancel() { clearTimeout(timer); }
  d.addEventListener('touchstart', start, { passive: true });
  ['touchend', 'touchmove', 'touchcancel', 'mouseup', 'mouseleave'].forEach(function (t) { d.addEventListener(t, cancel); });
  d.addEventListener('mousedown', start);
  d.addEventListener('contextmenu', function (e) { e.preventDefault(); });      // 避免长按弹出系统菜单
  d.addEventListener('click', function (e) {
    if (fired) { fired = false; e.stopImmediatePropagation(); e.preventDefault(); }
  }, true);
}
function makeCard(opt) {
  // opt: {square, img, name, sense(null=未抽到), id, locked, kind}
  var ghost = opt.sense === null;
  var sys = !ghost && opt.locked === 2;        // 系统锁定：不可兑换、用户不能改锁
  var locked = !ghost && !!opt.locked;
  if (!ghost && opt.wid !== undefined) cardMeta[opt.kind + ':' + opt.id] = { wid: opt.wid, name: opt.name };
  var ghostSelected = ghost && ghostSel && ghostSel.kind === opt.kind && ghostSel.wid === opt.wid;
  var d = el('div', 'c' + (opt.square ? ' sq' : '') + (ghost ? ' ghost' : '') + (sys ? ' sys' : '') +
    (!ghost && opt.sense >= threshold() ? ' hi' : '') + ((!ghost && selected.has(opt.id)) || ghostSelected ? ' sel' : ''));
  var ph = el('div', 'ph');
  var img = el('img'); img.alt = ''; img.loading = 'lazy';
  img.setAttribute('referrerpolicy', 'no-referrer');
  img.onerror = function () { img.onerror = null; img.src = DEFAULT_AVATAR; };
  img.src = opt.img || DEFAULT_AVATAR;
  ph.appendChild(img);
  var meta = el('div', 'meta');
  meta.appendChild(el('div', 'n', opt.name));
  meta.appendChild(el('div', 's', ghost ? '未抽到' : '情愫 ' + opt.sense + '%'));
  d.appendChild(ph); d.appendChild(meta);
  if (opt.wid !== undefined && opt.kind) bindLongPress(d, opt.kind, opt.wid);   // 自己的卡 / 未收集的卡都可长按进入详情
  if (ghost) d.onclick = function () { toggleGhost(opt); };   // 未收集的卡：没有选中已有卡牌时可选中一张，用来求购
  if (!ghost) {
    // 右上角小锁：默认打开；点击上锁(1)，再点解锁(0)；系统锁定(2)不可点击
    var lk = el('span', 'lock' + (locked  ? ' on' : '') + (sys ? ' sysl' : ''));
    var icon = $('lockTemplate').content.firstElementChild.cloneNode(true);
    icon.firstElementChild.setAttribute('href', locked ? '#iconLocked' : '#iconUnlocked');
    lk.appendChild(icon);
    lk.title = sys ? '系统锁定，不可修改' : (locked  ? '已上锁，点击解锁' : '点击上锁');
    lk.onclick = function (ev) {
      if (ev && ev.stopPropagation) ev.stopPropagation();   // 不触发选中
      if (!sys) setLock(opt.kind, opt.id, !locked );
    };
    d.appendChild(lk);
    if (!locked) d.onclick = function () { toggle(opt.id); };  // 未抽到、系统锁定的卡不能选中
  }
  return d;
}
  function setLock(kind, id, lock) {
    call('lock', { kind: kind, id: id, lock: lock }).then(function (d) {
      if (d.ok) {
        setLockedLocal(kind, id, d.locked);
        if (d.locked) {
          selected.delete(id);
          syncRequestTarget();
        }
        renderBody();
        renderDock();
      } else {
        toast(d.error || '操作失败');
        if (kind === 'idol') loadBook('idol'); else { load(); if (books['48']) { books['48'] = null; if (mode === 'book') loadBook('48'); } }
      }
    }).catch(function () { toast('网络错误'); });
  }
/* ---------- 背包 ---------- */
function bagItems() {
  var items = [];
  if (page === '48') {
    if (state) state.cards.forEach(function (c) {
      items.push({ id: c.id, wid: c.wife_id, name: c.name, img: '../img/' + encodeURIComponent(c.wife_id), sense: c.sense, locked: c.locked });
    });
    items.sort(function (a, b) { return b.sense - a.sense || a.name.localeCompare(b.name, 'zh-Hans-CN'); });
  } else {
    var b = books.idol;
    if (b && b.cards) Object.keys(b.cards).forEach(function (wid) {
      var m = idolIdx[wid] || { name: wid, img: '', region: '未分类', regionIndex: 9999 };
      b.cards[wid].forEach(function (c) {
        items.push({ id: c.id, wid: wid, name: m.name, img: m.img, sense: c.sense, locked: c.locked,
          region: m.region, regionIndex: m.regionIndex });
      });
    });
    if (idolBagSort === 'sense') {
      items.sort(function (a, b) { return b.sense - a.sense || a.name.localeCompare(b.name, 'zh-Hans-CN'); });
    } else {
      items.sort(function (a, b) {
        return a.regionIndex - b.regionIndex ||
          a.name.localeCompare(b.name, 'zh-Hans-CN') ||
          b.sense - a.sense ||
          a.id - b.id;
      });
    }
  }
  return items;
}
function renderBag() {
  var items = bagItems();
  var grid = $('grid'); grid.textContent = '';
  $('idolSort').hidden = !(page === 'idol' && mode === 'bag');
  $('sortSense').classList.toggle('on', idolBagSort === 'sense');
  $('sortMember').classList.toggle('on', idolBagSort === 'member');

  if (page === 'idol' && idolBagSort === 'member') {
    var currentRegion = null, regionGrid = null;
    items.forEach(function (it) {
      if (it.region !== currentRegion) {
        currentRegion = it.region;
        var heading = el('div', 'rg');
        heading.style.cursor = 'default';
        heading.appendChild(el('span', 'arrow', '▾'));
        heading.appendChild(el('span', '', currentRegion));
        grid.appendChild(heading);
        regionGrid = el('div', 'grid gpanel');
        grid.appendChild(regionGrid);
      }
      regionGrid.appendChild(makeCard({ square: square(), img: it.img, name: it.name, sense: it.sense, id: it.id, locked: it.locked, kind: page, wid: it.wid }));
    });
  } else {
    items.forEach(function (it) {
      grid.appendChild(makeCard({ square: square(), img: it.img, name: it.name, sense: it.sense, id: it.id, locked: it.locked, kind: page, wid: it.wid }));
    });
  }
  var ready = page === '48' ? !!state : !!books.idol;
  $('count').textContent = ready ? '共 ' + items.length + ' 张' : '';
  $('empty').textContent = ready ? '还没有卡牌，去群里抽几个老婆吧~' : '加载中…';
  $('empty').hidden = items.length > 0;
  // 一键选中未带走：已上锁(1)和系统锁定(2)的卡不选
  var low = items.filter(function (c) { return c.sense < threshold() && !c.locked; }).length;
  $('selLow').disabled = low === 0;
  $('selLow').textContent = '一键选中未带走' + (low ? '（' + low + '）' : '');
  $('clear').disabled = selected.size === 0;
}

/* ---------- 图鉴 ---------- */
function findGroupIn(b, key) {
  if (!b || !key) return null;
  for (var i = 0; i < b.regions.length; i++) {
    var rg = b.regions[i];
    for (var j = 0; j < rg.groups.length; j++) {
      if (rg.name + '\u0001' + rg.groups[j].name === key) return rg.groups[j];
    }
  }
  return null;
}
function appendMemberCards(grid, m) {
  var b = books[page];
  var list = b.cards[m.id];
  if (list && list.length) {
    // 抽到几次就展示几张卡
    list.forEach(function (c) {
      grid.appendChild(makeCard({ square: square(), img: memberImg(m), name: m.name, sense: c.sense, id: c.id, locked: c.locked, kind: page, wid: m.id }));
    });
  } else {
    grid.appendChild(makeCard({ square: square(), img: memberImg(m), name: m.name, sense: null, id: null, kind: page, wid: m.id }));
  }
}
function renderBookTags() {
  var box = $('cats'); box.textContent = '';
  groupGrid = null;
  var b = books[page], u = ui[page];
  if (!b) { box.appendChild(el('div', 'hint', '加载中…')); return; }
  if (b.error) { box.appendChild(el('div', 'hint', b.error)); return; }
  var first = el('div', 'chips');
  first.appendChild(el('span', 'chip all', '全部(' + b.owned + '/' + b.total + ')'));   // 不可点击
  box.appendChild(first);
  b.regions.forEach(function (rg) {
    var named = rg.name !== '';                 // 48 没有地区，直接显示团标签
    var open = !named || u.openRegions.has(rg.name);
    if (named) {
      // 城市名：点击展开/收起其下的团体标签
      var h = el('div', 'rg');
      h.appendChild(el('span', 'arrow', open ? '▾' : '▸'));
      h.appendChild(el('span', '', rg.name));
      h.appendChild(el('small', '', '(' + rg.owned + '/' + rg.total + ')'));
      h.onclick = function () {
        if (open) {
          u.openRegions.delete(rg.name);
          if (u.openKey && u.openKey.indexOf(rg.name + '\u0001') === 0) u.openKey = null;
        } else u.openRegions.add(rg.name);
        renderBookTags(); renderBookCards();
      };
      box.appendChild(h);
    }
    if (!open) return;
    var row = el('div', 'chips');
    rg.groups.forEach(function (g) {
      var key = rg.name + '\u0001' + g.name;
      var btn = el('button', 'chip' + (u.openKey === key ? ' on' : ''), g.name + '(' + g.owned + '/' + g.total + ')');
      if (g.style) btn.setAttribute('style', g.style);          // 队伍颜色（可为渐变）
      btn.onclick = function () {
        u.openKey = (u.openKey === key) ? null : key;
        renderBookTags(); renderBookCards();
      };
      row.appendChild(btn);
      if (u.openKey === key) {
        // 紧跟在该团标签之后、下一个标签之前，插入占满整行的容器，下一个标签被挤到下一行
        var panel = el('div', 'gpanel');
        var grid = el('div', 'grid');
        panel.appendChild(grid);
        row.appendChild(panel);
        groupGrid = grid;
      }
    });
    box.appendChild(row);
  });
}
function searchTerms() { return query.trim().toLowerCase().split(/\s+/).filter(Boolean); }
function renderBookCards() {
  // 搜索结果显示在搜索栏下方；团的卡片显示在各自的团标签之后（groupGrid）
  var sgrid = $('igrid'); sgrid.textContent = '';
  var title = $('gtitle'); title.textContent = '';
  var terms = searchTerms();
  $('cats').hidden = terms.length > 0;          // 搜索时隐藏城市和团名标签
  var b = books[page];
  var usable = !!b && !b.error;

  if (terms.length) {
    if (!usable) return;
    var hit = 0, shown = 0;
    b.regions.forEach(function (rg) {
      rg.groups.forEach(function (g) {
        g.members.forEach(function (m) {
          var key = (m.k || (m.name + ' ' + g.name)).toLowerCase();
          if (!terms.every(function (t) { return key.indexOf(t) !== -1; })) return;
          hit++;
          if (shown < SEARCH_LIMIT) { shown++; appendMemberCards(sgrid, m); }
        });
      });
    });
    title.textContent = hit ? '搜索结果 (' + hit + ')' : '没有找到匹配的成员';
    if (hit > shown) title.appendChild(el('small', '', '仅显示前 ' + shown + ' 个，请输入更多关键字缩小范围'));
    return;
  }

  var g = findGroupIn(b, ui[page].openKey);
  if (g && groupGrid) {
    groupGrid.textContent = '';
    g.members.forEach(function (m) { appendMemberCards(groupGrid, m); });
  }
}

/* ---------- 总渲染 ---------- */
function renderBody() { if (page === 'market') renderMarket(); else if (page === 'group') renderGroup(); else if (mode === 'bag') renderBag(); else renderBookCards(); }
function renderDock() {
  var hasSel = selected.size > 0, hasGhost = !!ghostSel;
  $('gain').textContent = gainOf();
  $('dock').classList.toggle('on', (page === '48' || page === 'idol') && (hasSel || hasGhost));
  // 选中已有卡牌：回收价 /（仅单张时）上架 / 回收 /（仅单张时）求购、详情；选中未收集的卡：求购、详情
  $('dockT').hidden = !hasSel;
  $('sell').hidden = !(hasSel && selected.size === 1);
  $('reqBtn').hidden = !hasGhost;
  $('detailBtn').hidden = !hasGhost;            // 自己的卡（单张选中）或未收集的卡：最右侧有「详情」
  $('redeem').hidden = !hasSel;
  $('redeem').disabled = busy || !hasSel;
  if (mode === 'bag') $('clear').disabled = selected.size === 0;
}
function renderModeUI() {
  var isCard = page === '48' || page === 'idol';
  markNav();
  $('groupSub').hidden = page !== 'group';
  $('mode').hidden = !isCard;
  renderSwitch('mode', mode === 'book');
  $('sub').hidden = !(page === '48' && mode === 'book');      // 只有 48 图鉴可选 按期数 / 按团
  $('subPeriod').classList.toggle('on', sub48 === 'period');
  $('subTeam').classList.toggle('on', sub48 === 'team');
}
function renderMain() {
  renderModeUI();
  var isCard = page === '48' || page === 'idol';
  document.body.classList.toggle('market-open', page === 'market');
  $('marketTools').hidden = page !== 'market';
  $('market').hidden = page !== 'market';
  $('group').hidden = page !== 'group';
  $('bag').hidden = !isCard || mode !== 'bag';
  $('cat').hidden = !isCard || mode !== 'book';
  if (isCard && mode === 'book') renderBookTags();
  renderBody();
  renderDock();
}
// 自己的求购收到了还没同意 / 拒绝的回应：账号栏下方横幅提醒，点击跳转到该求购
function renderBanners() {
  var box = $('banners'); box.textContent = '';
  (state.pending || []).forEach(function (p) {
    var b = el('div', 'banner', '您对「' + p.name + '」的求购有 ' + p.count + ' 条回应待处理，点击查看 ›');
    b.onclick = function () { location.href = '../r/' + token + '/' + p.request_id; };
    box.appendChild(b);
  });
}
function applyState(d) {
  state = d;
  renderGameMenu();
  reindex('48');
  renderTop(); renderBanners();
  if (page === '48') renderMain();
}
function loadBook(kind) {
  var path = kind === 'idol' ? 'idol' : 'star48?by=' + sub48;
  return call(path).then(function (d) {
    if (kind === '48' && d.by && d.by !== sub48) return;    // 已切换分类方式，丢弃过期数据
    if (!d.ok) d = { error: d.error || '加载失败', regions: [], cards: {}, total: 0, owned: 0 };
    books[kind] = d;
    if (kind === 'idol') indexIdol();
    reindex(kind);
    var u = ui[kind];
    if (u.openKey && !findGroupIn(d, u.openKey)) u.openKey = null;
    if (page === kind) renderMain();
  }).catch(function () { toast('网络错误'); });
}
function ensureData() {
  if (page === 'market' && !market) loadMarket();
  if (page === 'group' && !groupData) loadGroup();
  if (page === 'idol' && !books.idol) loadBook('idol');            // 地偶背包 / 图鉴都需要这份数据
  if (page === '48' && mode === 'book' && !books['48']) loadBook('48');
}
function resetView() {
  selected.clear(); ghostSel = null;
  query = ''; $('q').value = '';
}
function setPage(p) {
  if (p === page) return;
  if (CARD_PAGES.indexOf(p) < 0) { goPage(p); return; }   // 游戏在单独的页面
  history.replaceState(null, '', location.pathname + location.search + (p === '48' ? '' : '#' + p));
  if (p === 'market') { market = null; marketFilter = 'all'; }
  page = p; resetView();
  window.scrollTo(0, 0);
  renderMain(); ensureData();
}
function setMode(m) {
  if (mode === m) return;
  mode = m; resetView(); renderMain(); ensureData();
}
function setSub(x) {
  if (sub48 === x) return;
  sub48 = x; books['48'] = null;
  ui['48'].openKey = null; ui['48'].openRegions.clear();
  reindex('48'); resetView(); renderMain(); loadBook('48');
}


/* ---------- 价格输入框 ---------- */
var priceCb = null, priceMode = 'single', editCb = null, editOrig = '';
// 税：税后 = 税前 × (1 - 税率)，向下取整到一位小数；后端给钱时按同样的规则计算；一律向下取整到一位小数
function taxRate() { return state && state.tax_rate !== undefined ? Number(state.tax_rate) : 4; }
function tenths(v) { return Math.round(parseFloat(v) * 10); }                                   // "12.5" -> 125
function netOf(t) { return Math.floor(t * (100 - taxRate()) / 100 + 1e-9); }              // 税前 -> 税后（十分位整数）
function grossOf(t) { return Math.floor(t * 100 / (100 - taxRate()) + 1e-9); }            // 税后 -> 税前
function fmt10(t) { return (t / 10).toFixed(1); }
function validPrice(v) { return /^\d+(\.\d)?$/.test(v) && parseFloat(v) > 0; }
function numOrNull(v) { v = v.trim(); return v !== '' && !isNaN(parseFloat(v)) ? tenths(v) : null; }

// 求购：单个输入框
function askPrice(title, hint, cb) {
  priceMode = 'single';
  $('mTitle').hidden = false; $('mHint').hidden = false; $('mInput').hidden = false;
  $('mDual').hidden = true; $('mNote').hidden = true;
  $('mRowStd').hidden = false; $('mRowEdit').hidden = true;
  $('mTitle').textContent = title; $('mHint').textContent = hint;
  $('mInput').value = ''; priceCb = cb; $('modal').hidden = false;
  if ($('mInput').focus) $('mInput').focus();
}
// 出售：左「出售价格」右「您将会获得」，改任意一个另一个随之变化；只提交税前的出售价格
function askSell(cb) {
  priceMode = 'dual';
  $('mTitle').hidden = true; $('mHint').hidden = true; $('mInput').hidden = true;
  $('mDual').hidden = false; $('mNote').hidden = false;
  $('mRowStd').hidden = false; $('mRowEdit').hidden = true;
  $('mNote').textContent = '出售成交时将收取 ' + taxRate() + '% 的手续费';
  $('mLeft').value = ''; $('mRight').value = ''; priceCb = cb; $('modal').hidden = false;
  if ($('mLeft').focus) $('mLeft').focus();
}
// 自己出售中的商品：与出售时相同的两个输入框（自动填入原价），两个按钮：修改价格 / 下架
function askEditSale(o, onModify, onTakedown) {
  priceMode = 'dual';
  $('mTitle').hidden = false; $('mTitle').textContent = '出售「' + o.name + '」';
  $('mHint').hidden = true; $('mInput').hidden = true;
  $('mDual').hidden = false; $('mNote').hidden = false;
  $('mNote').textContent = '出售成交时将收取 ' + taxRate() + '% 的手续费';
  $('mLeft').value = o.price; $('mRight').value = fmt10(netOf(tenths(o.price)));
  $('mRowStd').hidden = true; $('mRowEdit').hidden = false;
  editOrig = o.price; editCb = { modify: onModify, takedown: onTakedown };
  priceCb = null; $('modal').hidden = false;
  if ($('mLeft').focus) $('mLeft').focus();
}
function closePrice() { $('modal').hidden = true; priceCb = null; editCb = null; }
function submitPrice() {
  if (editCb) { $('mReprice').onclick(); return; }        // 编辑出售时，回车 = 修改价格
  var v = (priceMode === 'dual' ? $('mLeft') : $('mInput')).value.trim();
  if (!validPrice(v)) { toast('请输入大于 0 的价格，最多一位小数'); return; }
  var cb = priceCb; closePrice();
  if (cb) cb(v);
}

/* ---------- 市场操作 ---------- */
function invalidateAll() {
  books['48'] = null; books.idol = null; market = null; groupData = null;
  reindex('48'); reindex('idol');
  ensureData();
}
function doAction(action, body, okMsg) {
  if (busy) return;
  busy = true; renderDock();
  return call(action, body).then(function (d) {
    busy = false;
    if (d.ok) {
      selected.clear(); ghostSel = null;
      if (d.state) applyState(d.state);
      invalidateAll();
      renderMain();
      toast(okMsg);
    } else {
      renderDock(); toast(d.error || '操作失败');
      market = null; ensureData();
    }
  }).catch(function () { busy = false; renderDock(); toast('网络错误'); });
}
// 上架：背包 / 图鉴里选中单张卡牌后，在底栏点「上架」
$('sell').onclick = function () {
  if (selected.size !== 1) return;
  var id = Array.from(selected)[0], kind = page;
  askSell(function (price) {
    doAction('sell', { kind: kind, id: id, price: price }, '上架成功');    // 只提交税前的出售价格
  });
};
// 求购：图鉴里选中一张未收集的卡后，在底栏点「求购」
$('reqBtn').onclick = function () {
  if (!ghostSel) return;
  var g = ghostSel;
  askPrice('求购「' + g.name + '」', '求购价格（发布时预扣，取消后退还）', function (price) {
    doAction('request', { kind: g.kind, wife_id: g.wid, price: price }, '求购已发布');
  });
};
$('detailBtn').onclick = function () { if (ghostSel) openDetail(ghostSel.kind, ghostSel.wid); };
$('mCancel').onclick = closePrice;
$('modal').addEventListener('click', function (e) { if (e.target === $('modal')) closePrice(); });   // 点空白处关闭
$('mReprice').onclick = function () {
  var v = $('mLeft').value.trim();
  if (!validPrice(v)) { toast('请输入大于 0 的价格，最多一位小数'); return; }
  if (tenths(v) === tenths(editOrig)) { toast('价格没有变化'); return; }
  var cb = editCb; closePrice();
  if (cb) cb.modify(v);
};
$('mTakedown').onclick = function () { var cb = editCb; closePrice(); if (cb) cb.takedown(); };
$('mOk').onclick = submitPrice;
$('mInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPrice(); });
$('mLeft').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPrice(); });
$('mRight').addEventListener('keydown', function (e) { if (e.key === 'Enter') submitPrice(); });
$('mLeft').addEventListener('input', function () {                // 出售价格 -> 您将会获得 = 左 × (1-税率)
  var t = numOrNull($('mLeft').value);
  $('mRight').value = t === null ? '' : fmt10(netOf(t));
});
$('mRight').addEventListener('input', function () {               // 您将会获得 -> 出售价格 = 右 ÷ (1-税率)
  var t = numOrNull($('mRight').value);
  $('mLeft').value = t === null ? '' : fmt10(grossOf(t));
});
$('mRight').addEventListener('change', function () {              // 输入结束后，按出售价格重新算一次，保证与后端实收一致
  var t = numOrNull($('mLeft').value);
  if (t !== null) $('mRight').value = fmt10(netOf(t));
});

/* ---------- 市场：两栏都沿用数据库的挂单时间倒序 ---------- */
var marketFilter = 'all', marketVersion = 0;
var marketFilters = $('marketFilter').querySelectorAll('button');

marketFilters.forEach(function (button) {
  button.onclick = function () {
    if (marketFilter === button.dataset.filter) return;
    marketFilter = button.dataset.filter;
    renderMarket();
  };
});
$('marketRefresh').onclick = function () { loadMarket(); };

function loadMarket() {
  var version = ++marketVersion;
  if (!market) $('sellsEmpty').textContent = $('reqsEmpty').textContent = '加载中…';
  $('marketRefresh').disabled = true;
  return call('market').then(function (d) {
    if (version !== marketVersion) return;
    if (!d.ok) throw new Error(d.error || '加载失败');
    market = d;
    if (page === 'market') renderMarket();
  }).catch(function (err) {
    if (version !== marketVersion || page !== 'market') return;
    if (!market) $('sellsEmpty').textContent = $('reqsEmpty').textContent = '加载失败';
    toast(err.message || '网络错误');
  }).finally(function () {
    if (version === marketVersion) $('marketRefresh').disabled = false;
  });
}
function marketMatch(o) {
  if (marketFilter === 'mine') return o.mine;
  return marketFilter === 'all' || marketFilter === (o.card_type === 1 ? 'idol' : '48');
}
function marketTime(sec, today) {
  if (!sec) return el('time');
  var date = new Date(sec * 1000);
  function pad(n) { return String(n).padStart(2, '0'); }
  var label = date.toDateString() === today ? pad(date.getHours()) + ':' + pad(date.getMinutes())
                                           : pad(date.getMonth() + 1) + '/' + pad(date.getDate());
  var time = el('time', '', label);
  time.dateTime = date.toISOString();
  return time;
}
function makeOrderRow(o, isSale, today) {
  var idol = o.card_type === 1;
  var row = el('button', 'market-row');
  row.type = 'button';
  var face = el('img', 'market-face');
  face.alt = ''; face.loading = 'lazy'; face.draggable = false;
  face.setAttribute('referrerpolicy', 'no-referrer');
  face.onerror = function () { face.onerror = null; face.src = DEFAULT_AVATAR; };
  face.src = idol ? (o.img || DEFAULT_AVATAR) : '../img/' + encodeURIComponent(o.wife_id);

  var info = el('span');
  var member = el('span', 'market-member');
  member.append(el('b', '', o.name), el('small', '', idol ? '地偶' : '48'));
  var quote = el('span', 'market-quote');
  var price = el('span', 'market-price');
  var coin = el('img'); coin.alt = '金币'; coin.src = '../static/primogem.webp';
  price.append(coin, el('span', '', o.price));
  quote.appendChild(price);
  if (isSale) {
    var sense = el('small', o.sense >= market.threshold ? 'high' : '', o.sense + '%');
    sense.title = '情愫 ' + o.sense + '%';
    quote.appendChild(sense);
  }
  info.append(member, quote);
  var meta = el('span', 'market-meta');
  var owner = o.mine ? (isSale ? '我的出售' : '我的求购') : o.user;
  meta.appendChild(el('span', o.mine ? 'mine' : '', owner));
  var time = marketTime(o.timestamp, today);
  meta.appendChild(time);
  row.title = [o.name, owner].filter(Boolean).join(' · ');
  row.append(face, info, meta);
  bindLongPress(row, idol ? 'idol' : '48', o.wife_id);
  row.onclick = isSale ? function () { onSale(o); } : function () { location.href = '../r/' + token + '/' + o.id; };
  return row;
}
function renderMarket() {
  var today = new Date().toDateString();
  marketFilters.forEach(function (button) {
    button.setAttribute('aria-pressed', String(button.dataset.filter === marketFilter));
  });
  function renderLane(id, orders, isSale) {
    var list = $(id), empty = $(id + 'Empty');
    var items = orders ? orders.filter(marketMatch) : [];
    $(id + 'Count').textContent = orders ? items.length : '–';
    list.textContent = '';
    list.hidden = !items.length;
    empty.hidden = !!items.length;
    empty.textContent = orders ? (isSale ? '暂无出售' : '暂无求购') : '加载中…';
    items.forEach(function (o) { list.appendChild(makeOrderRow(o, isSale, today)); });
    list.scrollTop = 0;
  }
  renderLane('sells', market && market.sells, true);
  renderLane('reqs', market && market.requests, false);
}
function onSale(o) {
  if (busy) return;
  if (o.mine) {                                      // 自己的出售：弹窗里可以修改价格或下架
    askEditSale(o,
      function (price) { doAction('reprice', { id: o.id, price: price }, '价格已修改'); },
      function () { doAction('cancel_sell', { id: o.id }, '已下架'); });
    return;
  }
  if (state && parseFloat(state.coins) < parseFloat(o.price)) { toast('金币不足'); return; }
  if (confirm('是否以 ' + o.price + ' 金币购买「' + o.name + '」（情愫 ' + o.sense + '%）？')) doAction('buy', { id: o.id, price: o.price }, '购买成功');   // 带上看到的价格，卖家刚改价时后端会拒绝
}

/* ---------- 群：本群带走偶像排名 ---------- */
function loadGroup() {
  return call('group').then(function (d) {
    if (!d.ok) { toast(d.error || '加载失败'); return; }
    groupData = d;
    if (page === 'group') renderGroup();
  }).catch(function () { toast('网络错误'); });
}
function setGroupKind(k) {
  if (groupKind === k) return;
  groupKind = k; renderGroup();
}
function renderGroup() {
  renderSwitch('groupSub', groupKind === 'idol');
  var box = $('grpList'); box.textContent = '';
  if (!groupData) { box.appendChild(el('div', 'empty small', '加载中…')); return; }
  var list = groupData.kinds[groupKind] || [];
  if (!list.length) { box.appendChild(el('div', 'empty small', '本群还没有注册账号')); return; }
  var max = list.reduce(function (m, u) { return Math.max(m, u.cnt); }, 0);   // 柱状条按最大值分配长度
  list.forEach(function (u) {
    var row = el('div', 'grow');
    var av = el('img', 'gav'); av.alt = ''; av.loading = 'lazy';
    av.setAttribute('referrerpolicy', 'no-referrer');
    av.onerror = function () { av.onerror = null; av.src = DEFAULT_AVATAR; };
    av.src = u.avatar || DEFAULT_AVATAR;
    var right = el('div', 'gr');
    var name = el('div', 'gn' + (u.mine ? ' mine' : ''), u.nick); name.title = u.nick;
    var line = el('div', 'gline');
    var bar = el('div', 'gbar'), fill = el('div', 'gfill');
    fill.style.width = (max > 0 ? u.cnt / max * 100 : 0) + '%';
    bar.appendChild(fill);
    line.appendChild(bar); line.appendChild(el('span', 'gcnt', String(u.cnt)));   // 数量标签只显示数字
    right.appendChild(name); right.appendChild(line);
    row.appendChild(av); row.appendChild(right);
    box.appendChild(row);
  });
  if (groupKind === '48') renderUpHistory(box);
}
// 历史 UP 池（仅 48）：每天本群的 UP 成员，右边是它当天被本群抽到的次数，从近到远
function renderUpHistory(box) {
  box.appendChild(el('div', 'mtitle', '历史UP池'));
  var up = groupData.up_history || [];
  if (!up.length) { box.appendChild(el('div', 'empty small', '暂无记录')); return; }
  up.forEach(function (u) {
    var row = el('div', 'grow');
    var av = el('img', 'gav up'); av.alt = ''; av.loading = 'lazy';
    av.setAttribute('referrerpolicy', 'no-referrer');
    av.onerror = function () { av.onerror = null; av.src = DEFAULT_AVATAR; };
    av.src = '../img/' + encodeURIComponent(u.wife_id);
    var right = el('div', 'gr');
    var name = el('div', 'gn', u.name); name.title = u.name;
    right.appendChild(name); right.appendChild(el('div', 'gd', u.day));
    var cnt = el('span', 'gcnt', u.count + ' 次'); cnt.title = '当天被抽到的次数';
    row.appendChild(av); row.appendChild(right); row.appendChild(cnt);
    box.appendChild(row);
  });
}

var searchTimer = null;
$('q').addEventListener('input', function () {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(function () {
    query = $('q').value;
    if (!searchTerms().length) renderBookTags();
    renderBookCards();
  }, 150);
});
$('grpSub48').onclick = function () { setGroupKind('48'); };
$('grpSubIdol').onclick = function () { setGroupKind('idol'); };
$('mBag').onclick = function () { setMode('bag'); };
$('mBook').onclick = function () { setMode('book'); };
$('sortSense').onclick = function () {
  if (idolBagSort === 'sense') return;
  idolBagSort = 'sense'; renderBag();
};
$('sortMember').onclick = function () {
  if (idolBagSort === 'member') return;
  idolBagSort = 'member'; renderBag();
};
var touchX = null;                                         // 在滑块上左右滑动也可切换
$('mode').addEventListener('touchstart', function (e) { touchX = e.touches[0].clientX; });
$('mode').addEventListener('touchend', function (e) {
  if (touchX === null) return;
  var dx = e.changedTouches[0].clientX - touchX; touchX = null;
  if (Math.abs(dx) <= 12) return;
  if (e.cancelable) e.preventDefault();   // 滑动后不再触发起点按钮的点击
  setMode(dx > 0 ? 'book' : 'bag');
});
$('mode').addEventListener('touchcancel', function () { touchX = null; });
$('subPeriod').onclick = function () { setSub('period'); };
$('subTeam').onclick = function () { setSub('team'); };

function clearSel() { selected.clear(); ghostSel = null; renderBody(); renderDock(); }
$('clear').onclick = clearSel;
$('selLow').onclick = function () {
  bagItems().forEach(function (c) { if (c.sense < threshold() && !c.locked) selected.add(c.id); });
  renderBody(); renderDock();
};
$('redeem').onclick = function () {
  if (busy || !selected.size) return;
  if (!confirm('确认回收选中的 ' + selected.size + ' 张卡牌，回收价 ' + gainOf() + ' 金币？回收后卡牌将不再显示。')) return;
  var kind = page;
  busy = true; renderTop(); renderDock();
  function refreshBooks() {
    if (kind === 'idol') loadBook('idol');
    else { books['48'] = null; if (mode === 'book') loadBook('48'); }
  }
  call('redeem', { kind: kind, ids: Array.from(selected) }).then(function (d) {
    busy = false;
    if (d.ok) {
      selected.clear();
      applyState(d);
      refreshBooks();
      toast('回收成功，获得 ' + d.gained + ' 金币');
    } else {
      renderTop(); renderDock(); toast(d.error || '兑换失败');
      load(); refreshBooks();
    }
  }).catch(function () { busy = false; renderTop(); renderDock(); toast('网络错误'); });
};

function load() {
  return call('state').then(function (d) {
    if (!d.ok) { if (!d.invalid) showFatal(d.error); return; }
    applyState(d);
  }).catch(function () { toast('网络错误'); });
}
hooks.apply = applyState;
hooks.setPage = setPage;
var key = location.hash.slice(1);
if (['sense', 'keno', 'hilo'].indexOf(key) >= 0) { location.replace('../g/' + token + '#' + key); return; }   // 旧链接
page = CARD_PAGES.indexOf(key) >= 0 ? key : '48';
renderMain();
ensureData();
load();
})();
