(function () {
/* ---------- 游戏 / 共享导航、下注与抽卡同步 ---------- */
var gamePending = false;
var gamePages = {
  sense: { controls:senseControls, refresh:senseRequest, history:true },
  keno:  { controls:kenoControls, refresh:kenoRequest },
  hilo:  { controls:gameControls, refresh:gameRequest, history:true }
};
function gameChips(id, values, stake, locked, choose) {
  var bets = $(id);
  if (bets.dataset.list !== values.join(',')) {
    bets.dataset.list = values.join(',');
    bets.textContent = '';
    values.forEach(function (n) {
      var b = el('button','',String(n)); b.dataset.bet = b.value = n;
      b.onclick = function () { choose(n); };
      bets.appendChild(b);
    });
  }
  Array.from(bets.children).forEach(function (b) {
    b.disabled = locked;
    b.setAttribute('aria-pressed', String(+b.value === stake));
  });
}
async function drawRequest(body, accept, fail) {
  if (page !== body.game || busy || gamePending) return;
  gamePending = true;
  renderTop();
  var controller = new AbortController(), timer = setTimeout(function () { controller.abort(); },15000);
  try {
    var data = await call('game',body,controller.signal);
    if (!data.ok) throw new Error(data.error || '同步失败');
    state.coins = data.coins;
    accept(data);
    if (data.stale) toast('已同步最新一局');
  } catch (err) {
    var msg = err.name === 'AbortError' || err.name === 'TypeError' ? '网络异常，请重新同步' : err.message;
    fail(msg); toast(msg);
  } finally {
    clearTimeout(timer); gamePending = false; renderTop();
  }
}
$('gameRefresh').onclick = function () { gamePages[page].refresh('state',true); };

/* ---------- 游戏 / 猜情愫 ---------- */
var senseData = null, senseKind = '48', senseError = '';
var senseTotal = 101;
var senseDraft = { '48': {side:'high',target:2,stake:10}, idol: {side:'high',target:2,stake:10} };
function senseCondition(t) { return (t.side === 'low' ? '<' : '>') + t.target; }
function senseLabel(k) { return k === 'idol' ? '地偶' : '48'; }
function senseTime(sec) {
  return new Date(sec * 1000).toLocaleString('zh-CN', {hour12:false});
}
function senseCard(t) {
  var c = t.card, kind = senseLabel(t.kind);
  var tile = el('figure','mini');
  tile.title = kind + ' · ' + c.name + ' · 情愫 ' + c.sense + '\n下注 ' + t.stake + ' · ' + senseTime(t.placed) + '\n抽卡 ' + senseTime(c.drawn);
  tile.appendChild(el('div','sense-target',senseCondition(t)));
  var face = el('div','tiny'), img = el('img');
  img.alt = c.name; img.loading = 'lazy'; img.draggable = false;
  face.append(img, el('b','sense-value',c.sense), el('span','sense-kind',kind));
  img.onerror = function () { img.replaceWith(el('span','sense-missing',c.name || c.wid)); };
  var src = t.kind === 'idol' ? c.img : '../img/' + encodeURIComponent(c.wid);
  if (src) img.src = src; else img.onerror();
  tile.append(face, el('figcaption','factor' + (t.paid ? '' : ' loss'), (t.net >= 0 ? '+' : '') + money(t.net)));
  return tile;
}
function senseControls() {
  var d = senseData, k = senseKind, t = d && d.tickets[k], draft = senseDraft[k];
  var locked = busy || gamePending, offline = !d || d.disabled || !d.available.includes(k);
  var blocked = locked || offline || !!t;
  renderSwitch('senseSwitch', k === 'idol');
  $('senseSwitch').querySelectorAll('button').forEach(function (b) {
    var entry = d && d.tickets[b.dataset.kind], tag = b.querySelector('small');
    tag.hidden = !entry;
    if (entry) {
      tag.textContent = !entry.card ? '待抽' : entry.paid ? '待领' : '未中';
      tag.classList.toggle('ready', !!entry.paid);
    }
    b.disabled = locked;
  });
  $('senseHighMode').disabled = $('senseLow').disabled = $('senseHigh').disabled = blocked;
  $('senseRange').disabled = blocked;
  renderSenseQuote(t || draft);
  var stake = (t || draft).stake;
  gameChips('senseBets',d ? d.bets : [],stake,blocked,function (n) {
    senseDraft[senseKind].stake = n; senseControls();
  });
  var action = $('senseAction'), note = $('senseNote');
  action.className = ''; action.disabled = locked; note.textContent = '';
  if (!d) {
    action.textContent = gamePending ? '同步中…' : '重新同步';
    note.textContent = senseError;
  } else if (t) {
    if (!t.card) {
      action.className = 'wait'; action.disabled = true;
      action.textContent = '已下注，等待抽卡';
    } else {
      action.className = t.paid ? 'cashout' : 'ended';
      action.textContent = t.paid ? '领取奖励 · ' + money(t.paid) : '结束';
      note.textContent = t.card.name + ' · 情愫 ' + t.card.sense + ' · ' + (t.paid ? '猜中' : '未猜中');
    }
  } else {
    var short = parseFloat(state.coins) < stake;
    action.disabled = blocked || short;
    action.textContent = offline ? '暂不可下注' : short ? '金币不足' : '下注 ' + stake + ' 金币';
  }
}
// 拖动时只更新报价与滑块，不重绘卡池、注额和操作按钮。
function renderSenseQuote(q) {
  var low = q.side === 'low', target = q.target, range = $('senseRange');
  // 旧注没有 total，仍按 100 点的原报价展示，实际返还以保存的 prize 为准。
  var total = q.total ?? (q.prize == null ? senseTotal : 100);
  var hits = low ? target - 1 : total - target;
  var prize = q.prize ?? Math.floor(q.stake * 10 * 99 * total / (100 * hits));
  $('senseHighMode').checked = !low;
  $('senseLow').setAttribute('aria-pressed',String(low));
  $('senseHigh').setAttribute('aria-pressed',String(!low));
  $('senseTarget').textContent = senseCondition(q);
  // 旧版可能留有 >1 的未结算竞猜，仅在锁定状态还原原刻度。
  var min = target === 1 ? '1' : '2', max = String(total - 1);
  if (range.max !== max) {
    range.max = max;
    $('senseTicks').lastElementChild.textContent = max;
  }
  if (range.min !== min) {
    range.min = min;
    $('senseTicks').firstElementChild.textContent = min;
  }
  if (range.valueAsNumber !== target) range.value = target;
  range.setAttribute('aria-valuetext',(low ? '低于 ' : '高于 ') + target);
  $('senseMinus').disabled = range.disabled || target <= 2;
  $('sensePlus').disabled = range.disabled || target >= total - 1;
  var track = $('senseTrack');
  track.classList.toggle('low',low);
  track.style.setProperty('--cut', ((target - range.min) / (range.max - range.min) * 100) + '%');
  $('senseChance').textContent = Number((100 * hits / total).toFixed(2)) + '%';
  $('senseMulti').textContent = Number((99 * total / (100 * hits)).toFixed(4)) + '×';
  $('sensePrize').textContent = money(prize);
}
function setSenseSide(side) {
  var q = senseDraft[senseKind];
  if ($('senseHighMode').disabled || q.side === side) return;
  // 切换方向保持同样的可命中点数，例如 >80 与 <22 都有 21 种。
  q.side = side;
  q.target = senseTotal + 1 - q.target;
  renderSenseQuote(q);
}
$('senseHighMode').onchange = function () { setSenseSide(this.checked ? 'high' : 'low'); };
$('senseLow').onclick = function () { setSenseSide('low'); };
$('senseHigh').onclick = function () { setSenseSide('high'); };
function setSenseTarget(n) {
  if ($('senseRange').disabled) return;
  var q = senseDraft[senseKind];
  q.target = Math.max(2,Math.min(senseTotal - 1,n));
  renderSenseQuote(q);
}
$('senseRange').oninput = function () { setSenseTarget(+this.value); };
$('senseMinus').onclick = function () { setSenseTarget(+$('senseRange').value - 1); };
$('sensePlus').onclick = function () { setSenseTarget(+$('senseRange').value + 1); };
$('senseSwitch').querySelectorAll('button').forEach(function (b) {
  b.onclick = function () { senseKind = b.dataset.kind; senseControls(); };
});
$('senseAction').onclick = function () {
  if (!senseData) return senseRequest('state');
  var t = senseData.tickets[senseKind];
  if (!t) return senseRequest('play');
  if (t.card) senseRequest(t.paid ? 'cashout' : 'finish');
};
function senseRequest(action, manual) {
  var k = senseKind, body = {game:'sense', action:action};
  if (action !== 'state') {
    body.kind = k; body.round = senseData.round;
    if (action === 'play') {
      var draft = senseDraft[k];
      body.side = draft.side; body.target = draft.target; body.bet = draft.stake;
    }
  }
  senseError = '';
  return drawRequest(body, function (data) {
    var entering = !senseData;
    senseData = data;
    if (entering) {
      var active = Object.keys(data.tickets);
      senseKind = active.find(function (key) { return data.tickets[key].card; }) ||
                  active[0] || (data.available.includes(k) ? k : data.available[0]) || '48';
    }
    Object.keys(senseDraft).forEach(function (key) {
      var t = data.tickets[key];
      if (t) senseDraft[key] = {side:t.side || 'high', target:Math.max(2,t.target), stake:t.stake};
      if (!data.bets.includes(senseDraft[key].stake)) senseDraft[key].stake = data.bets[0];
    });
    if (data.event) toast(data.event.paid ? '已领取 ' + money(data.event.paid) + ' 金币' : '本局已结束');
    else if (!data.stale && action === 'play') toast(senseLabel(k) + ' 下注成功');
    else if (manual) toast('已刷新两个卡池');
  }, function (msg) { senseData = null; senseError = msg; });
}

/* ---------- 游戏 / 48 Keno ---------- */
var kenoData = null, kenoDraft = {period:[],team:[],stake:10};
var kenoAxes = {period:'期数', team:'队伍'};
function kenoMembers(pool, draft) {
  if (!draft.period.length && !draft.team.length) return [];
  return pool.members.filter(function (m) {
    return (!draft.period.length || draft.period.includes(m.period)) &&
           (!draft.team.length || draft.team.includes(m.team));
  });
}
function kenoQuote(pool, members) {
  var p = 0, odds = [], upMatch = false;
  if (pool && members.length) {
    var weight = members.reduce(function (n,m) { return n+m.weight; }, 0);
    upMatch = pool.rate > 0 && members.some(function (m) { return m.wid === pool.up; });
    p = (1-pool.rate)*weight/pool.size + (upMatch ? pool.rate : 0);
    var mean = kenoData.weights.reduce(function (sum,w,k) {
      return sum + w*[1,5,10,10,5,1][k]*Math.pow(p,k)*Math.pow(1-p,5-k);
    }, 0);
    if (mean) odds = kenoData.weights.slice(1).map(function (w) { return w*kenoData.rtp/mean; });
  }
  return {chance:p, odds:odds, upMatch:upMatch};
}
// 逐项随机缩小交集，保留至少 1/10 的成员。最后只勾选实际有贡献的期数和队伍。
function randomKenoChoices(pool) {
  var min = Math.ceil(pool.total / 10), max = pool.limit;
  if (min > max || min < 1) return null;
  var goal = min + Math.floor(Math.random() * (max - min + 1));
  function choose(members) {
    if (members.length < min) return null;
    var rows = members, options = [];
    ['period','team'].forEach(function (axis) {
      var values = new Set(rows.map(function (m) { return m[axis]; }));
      values.forEach(function (value) { options.push({axis:axis, value:value}); });
    });
    while (rows.length > goal && options.length) {
      var index = Math.floor(Math.random() * options.length);
      var option = options[index];
      options[index] = options[options.length-1]; options.pop();
      var rest = rows.filter(function (m) { return m[option.axis] !== option.value; });
      if (rest.length >= min) rows = rest;
    }
    if (rows.length > max) {
      // 只剩一个不可拆分的超大交集。合法组合必须排除其期数或队伍之一。
      var first = rows[0];
      return choose(members.filter(function (m) { return m.period !== first.period; })) ||
             choose(members.filter(function (m) { return m.team !== first.team; }));
    }
    return {
      period:Array.from(new Set(rows.map(function (m) { return m.period; }))),
      team:Array.from(new Set(rows.map(function (m) { return m.team; })))
    };
  }
  return choose(pool.members);
}
$('kenoRepeat').onclick = function () {
  if (page !== 'keno' || this.disabled || !kenoData || !kenoData.previous || kenoData.ticket) return;
  // 只复用筛选项，重新读取当前成员和 UP。不会自动下注或改变注额。
  kenoRequest('state',false,true);
};
function repeatKeno(data) {
  var pool = data.pool, pick = data.previous;
  if (data.ticket || !pool || !pick || data.disabled) return toast('当前无法沿用上一局');
  var valid = Object.keys(kenoAxes).every(function (axis) {
    return pick[axis].every(function (value) { return pool[axis].includes(value); });
  });
  if (!valid) return toast('上一局的期数或队伍已变更');
  var count = kenoMembers(pool,pick).length;
  if (!count || count > pool.limit) return toast('上一局的条件已不符合人数限制');
  kenoDraft = {period:pick.period.slice(), team:pick.team.slice(), stake:kenoDraft.stake};
}
$('kenoRandom').onclick = function () {
  if (page !== 'keno' || this.disabled || !kenoData || !kenoData.pool || kenoData.ticket) return;
  var pick = randomKenoChoices(kenoData.pool);
  if (!pick) return toast('当前卡池没有符合人数范围的组合');
  kenoDraft = {period:pick.period, team:pick.team, stake:kenoDraft.stake};
  kenoControls();
};
function kenoToggle(axis, input) {
  var pool = kenoData.pool, value = input.value, current = kenoDraft[axis];
  var next = Object.assign({},kenoDraft);
  next[axis] = input.checked ? current.concat(value) : current.filter(function (v) { return v !== value; });
  var count = kenoMembers(pool,next).length;
  if (count > pool.limit) {
    var limit = pool.limit;
    input.checked = !input.checked;
    // 两个大分类的交集可能合法。允许一次性勾选一对合法条件，不暂存超限选择。
    if (!kenoDraft.period.length && !kenoDraft.team.length && offerPair(axis,next,limit,input)) return;
    if (input.checked && !next[axis].length) {
      kenoDraft.period = []; kenoDraft.team = [];
      kenoControls(); toast('剩余条件超限，已清空');
    } else toast('最多可选中 ' + limit + ' 人');
    return;
  }
  kenoDraft = next; kenoControls();
}
function offerPair(axis, next, limit, input) {
  var other = axis === 'period' ? 'team' : 'period', box = $('pairOptions');
  box.textContent = '';
  kenoData.pool[other].forEach(function (value) {
    var pair = Object.assign({},next); pair[other] = [value];
    var n = kenoMembers(kenoData.pool,pair).length;
    if (!n || n > limit) return;
    var b = el('button','',value+' · '+n+' 人');
    b.onclick = function () { closeGameRules(); kenoDraft = pair; kenoControls(); };
    box.appendChild(b);
  });
  if (!box.childElementCount) return false;
  showSheet('pair',input);
  $('rulesTitle').textContent = '超过 '+limit+' 人，搭配'+kenoAxes[other]+'选择';
  return true;
}
function kenoOptions(pool,t,locked) {
  Object.keys(kenoAxes).forEach(function (axis) {
    var box = $(axis === 'period' ? 'kenoPeriod' : 'kenoTeam');
    var values = t ? t[axis] : pool ? pool[axis] : [];
    var key = JSON.stringify(values);
    if (box.dataset.key !== key) {
      box.dataset.key = key;
      box.replaceChildren(el('strong','',kenoAxes[axis]));
      values.forEach(function (value) {
        var label = el('label'), input = el('input');
        input.type = 'checkbox'; input.value = value; input.autocomplete = 'off';
        input.onchange = function () { kenoToggle(axis,input); };
        label.append(input,el('span','',value)); box.appendChild(label);
      });
      if (!values.length && t) box.appendChild(el('span','','不限'));
    }
    box.hidden = !pool && !t;
    box.querySelectorAll('input').forEach(function (b) {
      b.disabled = locked;
      b.checked = (t || kenoDraft)[axis].includes(b.value);
    });
  });
}
function kenoCards(t, members) {
  var box = $('kenoCards'), cards = t ? t.cards : members;
  var key = (t ? 'live' : 'preview')+JSON.stringify(cards);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.classList.toggle('live',!!t);
  box.setAttribute('aria-label',t ? '本局五次抽卡' : '符合条件的成员');
  box.textContent = '';
  for (var i=0; i<(t ? 5 : cards.length); i++) {
    var card = cards[i], tile = el('figure'), face = el('div','keno-face');
    tile.appendChild(face);
    if (!card) {
      face.classList.add('empty'); face.textContent = i+1;
    } else {
      var img = el('img');
      img.alt = ''; img.draggable = false; img.loading = 'lazy';
      img.onerror = function () { this.src = DEFAULT_AVATAR; this.onerror = null; };
      img.src = '../img/'+encodeURIComponent(card.wid);
      face.appendChild(img);
      if (t) face.appendChild(el('b',card.hit ? 'hit' : '',card.hit ? '命中' : '未中'));
      tile.title = card.name;
      tile.appendChild(el('figcaption','',card.name));
    }
    box.appendChild(tile);
  }
  box.scrollLeft = 0;
}
function kenoControls() {
  var d = kenoData, pool = d && d.pool, t = d && d.ticket, locked = busy || gamePending;
  var members = pool ? kenoMembers(pool,kenoDraft) : [];
  var q = t || kenoQuote(pool,members), stake = (t || kenoDraft).stake;
  var blocked = locked || !pool || d.disabled || !!t;
  $('kenoRandom').disabled = blocked;
  $('kenoRepeat').disabled = blocked || !d.previous;
  $('kenoCount').textContent = t ? '已抽 '+t.cards.length+'/5 · 命中 '+t.hits+' 张' : '符合 '+members.length+' 人';
  $('kenoChanceLabel').textContent = '每抽命中率';
  $('kenoUp').hidden = !q.upMatch;
  $('kenoChance').parentElement.hidden = !!t && t.paid != null;
  $('kenoChance').textContent = q.chance ? Number((100*q.chance).toFixed(4))+'%' : '—';
  kenoCards(t,members);
  kenoOptions(pool,t,blocked);
  var odds = $('kenoOdds'); odds.textContent = '';
  for (var i=1; i<=5; i++) {
    var value = q.odds[i-1], cell = el('div',t && t.hits === i ? 'hit' : '', '中 '+i);
    var text = value ? Number(value.toFixed(value>=1000 ? 1 : 2))+'×' : '—';
    cell.appendChild(el('b','',text));
    if (value) cell.title = Number(value.toFixed(6))+'×';
    odds.appendChild(cell);
  }
  gameChips('kenoBets',d ? d.bets : [],stake,blocked,function (n) { kenoDraft.stake=n; kenoControls(); });
  var btn = $('kenoAction');
  btn.className = ''; btn.disabled = locked;
  if (!d) btn.textContent = gamePending ? '同步中…' : '重新同步';
  else if (t && t.paid == null) {
    btn.disabled = true; btn.className = 'wait'; btn.textContent = '已下注，等待抽卡';
  } else if (t) {
    btn.className = t.paid ? 'cashout' : 'ended';
    btn.textContent = t.paid ? '领取奖励 · '+money(t.paid) : '结束';
  } else {
    var poor = Number(state.coins)<stake;
    btn.disabled = blocked || poor || !q.chance || members.length > pool.limit;
    btn.textContent = !pool || d.disabled ? '暂不可下注' : poor ? '金币不足' : '下注 '+stake+' 金币';
  }
}
function applyKeno(data) {
  kenoData = data;
  var pool = data.pool, t = data.ticket;
  if (t) kenoDraft = {period:t.period.slice(), team:t.team.slice(), stake:t.stake};
  else if (data.event) kenoDraft = {period:[],team:[],stake:kenoDraft.stake};
  if (pool) {
    Object.keys(kenoAxes).forEach(function (key) {
      kenoDraft[key] = kenoDraft[key].filter(function (v) { return pool[key].includes(v); });
    });
    if (kenoMembers(pool,kenoDraft).length > pool.limit) {
      kenoDraft.period = []; kenoDraft.team = [];
    }
  }
}
function kenoRequest(action,manual,repeat) {
  var body = {game:'keno',action:action};
  if (action !== 'state') body.round = kenoData.round;
  if (action === 'play') Object.assign(body,{kind:'48',version:kenoData.pool.version,
    period:kenoDraft.period,team:kenoDraft.team,bet:kenoDraft.stake});
  return drawRequest(body,function (data) {
    applyKeno(data);
    if (repeat) return repeatKeno(data);
    if (data.event) toast(data.event.paid ? '已领取 '+money(data.event.paid)+' 金币' : '本局已结束');
    else if (!data.stale && action === 'play') toast('下注成功');
    else if (manual) toast('已刷新');
  },function () { kenoData = null; });
}
$('kenoAction').onclick = function () {
  if (!kenoData) return kenoRequest('state');
  var t = kenoData.ticket;
  if (!t) return kenoRequest('play');
  if (t.paid != null) kenoRequest(t.paid ? 'cashout' : 'finish');
};

// 只在牌局页可见且未抽满时同步。后台读取不阻塞切页，过期响应不能覆盖手动操作。
var watching = false;
async function watchKeno() {
  var last = kenoData;
  if (page !== 'keno' || document.hidden || watching || busy || gamePending ||
      !last || !last.ticket || last.ticket.paid != null) return;
  watching = true;
  var controller = new AbortController(), timer = setTimeout(function () { controller.abort(); },10000);
  try {
    var d = await call('game',{game:'keno',action:'state',progress:true},controller.signal);
    if (page !== 'keno' || last !== kenoData || busy || gamePending || !d.ok) return;
    if (!d.ticket) return kenoRequest('state');
    if (last.round !== d.round || last.ticket.upMatch !== d.ticket.upMatch || state.coins !== d.coins) {
      applyKeno(d); state.coins = d.coins; renderTop();
    }
  } catch (err) { /* 网络恢复后自动重试，保留已经显示的牌。 */ }
  finally { clearTimeout(timer); watching = false; }
}
setInterval(watchKeno,8000);
document.addEventListener('visibilitychange',watchKeno);

/* ---------- 游戏 / Hi-Lo ---------- */
var hand = null, gameBet = null;
function enableHiloDrag(box, board) {
  var drag = null;
  // 按可移动距离的比例定位，旋转屏幕或金额变宽时仍在面板内。
  function percent(offset, space) {
    return (space > 0 ? Math.max(0, Math.min(1, offset / space)) * 100 : 0) + '%';
  }
  box.addEventListener('pointerdown', function (e) {
    if (drag || !e.isPrimary || e.button !== 0) return;
    var rect = box.getBoundingClientRect();
    box.setPointerCapture(e.pointerId);
    drag = { id:e.pointerId, dx:e.clientX - rect.left, dy:e.clientY - rect.top };
    box.classList.add('dragging');
  });
  box.addEventListener('pointermove', function (e) {
    if (!drag || drag.id !== e.pointerId) return;
    var area = board.getBoundingClientRect(), rect = box.getBoundingClientRect();
    box.style.setProperty('--net-x', percent(e.clientX - drag.dx - area.left, area.width - rect.width));
    box.style.setProperty('--net-y', percent(e.clientY - drag.dy - area.top, area.height - rect.height));
    box.classList.add('moved');
  });
  function stop(e) {
    if (!drag || drag.id !== e.pointerId) return;
    drag = null;
    box.classList.remove('dragging');
  }
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (type) {
    box.addEventListener(type, stop);
  });
}
enableHiloDrag($('hiloFloat'), $('hilo'));

// 当前页面内累计，按十分之一金币计算。只在本窗口收到本局结算时调用。
var hiloNet10 = 0;
function recordHiloResult(ev) {
  hiloNet10 += ev.paid - ev.stake * 10;
  var amount = $('hiloNet');
  amount.textContent = (hiloNet10 > 0 ? '+' : '') + money(hiloNet10);
  amount.className = hiloNet10 > 0 ? 'gain' : hiloNet10 < 0 ? 'loss' : '';
}
var ranks = ['', 'A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K'];
var suits = ['♠', '♥', '♣', '♦'];
function gameText(text, kind) {
  $('gameStatus').className = 'verdict ' + (kind || '');
  $('gameMsg').textContent = text;
}
function pokerFace(box, card) {
  var old = box.querySelector('.poker-front');
  if (old) old.remove();
  if (!card) return;
  var face = el('div', 'poker-side poker-front' + (card.suit % 2 ? ' red' : ''));
  // 旧记录没有成员编号，或成员图片不可用时，保留可识别的普通牌面。
  var pip = el('span','plain-suit',suits[card.suit]);
  face.appendChild(pip);
  if (/^[0-9]{1,12}$/.test(String(card.wid))) {
    var image = el('img');
    image.alt = ''; image.draggable = false;
    image.onload = function () { pip.remove(); };
    var src = '../img/' + encodeURIComponent(card.wid) + '?hilo=1';
    image.onerror = function () {
      // 前端独立请求失败时仅重试原图，不再次发牌或触发游戏操作。
      image.onerror = function () { image.remove(); };
      image.src = src + '&retry=' + Date.now();
    };
    image.src = src;
    face.appendChild(image);
  }
  var corner = el('div', 'corner', ranks[card.rank]);
  corner.appendChild(el('b', '', suits[card.suit]));
  face.appendChild(corner);
  var end = corner.cloneNode(true);
  end.classList.add('end'); end.setAttribute('aria-hidden', 'true');
  face.appendChild(end);
  box.appendChild(face);
}
var finished = false;
var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
var guesses = [$('guessHigh'), $('guessSame'), $('guessLow')];
var labels = {high:'高', same:'同点', low:'低', ge:'高或同', le:'低或同'};
function money(n) { return (n / 10).toFixed(1); }
function sleep(ms) { return new Promise(function (done) { setTimeout(done, ms); }); }
function preference(name, fallback) {
  try { var v = localStorage.getItem('hilo.'+name); return v === null ? fallback : v === '1'; }
  catch (err) { return fallback; }
}
function savePref(name, yes) {
  try { localStorage.setItem('hilo.' + name, yes ? '1' : '0'); } catch (err) {}
}
// 只在本次游戏页面内沿用选择。未结束的局由服务器恢复模式。
var classicMode = false;
$('keepCard').checked = preference('keep', false);
function celebrate(collect) {
  if (reducedMotion.matches) return;
  var box = $('burst'), pos = box.getBoundingClientRect(), target = $('coins').getBoundingClientRect();
  for (var i=0; i<(collect ? 35 : 16); i++) {
    var dot = el('i','spark'), theta = Math.PI * 2 * Math.random(), distance = 65 + Math.random() * 165;
    dot.style.left = collect ? '50%' : '72%';
    dot.style.setProperty('--dx', Math.cos(theta)*distance+'px');
    dot.style.setProperty('--dy', Math.sin(theta)*distance+'px');
    dot.style.setProperty('--spark',['#ffe283','#97ffde','#aba2ff','#fff'][i%4]);
    dot.style.animationDelay = (i%6)*.018+'s'; box.appendChild(dot);
  }
  setTimeout(function () { box.textContent = ''; },1000);
  if (!collect) return;
  for (var j=0; j<7; j++) {
    var coin = el('img','flying-coin'), x = pos.left+pos.width/2, y = pos.top+pos.height/2;
    coin.src = '../static/primogem.webp'; coin.alt = '';
    coin.style.left = x+'px'; coin.style.top = y+'px';
    coin.style.setProperty('--arc', (j-3)*18+'px');
    coin.style.setProperty('--dx',target.left-x+'px'); coin.style.setProperty('--dy',target.top-y+'px');
    coin.style.animationDelay = j*.045+'s'; document.body.appendChild(coin);
    setTimeout(function (img) { img.remove(); },1150,coin);
  }
}
function factorNumber(x) { return Number(x.toFixed(x < 10 ? 3 : 2)); }
function factorText(x) { return factorNumber(x)+'×'; }
function score(v, from) {
  $('winCount').textContent = v.wins+' 连中';
  var node = $('multiple'), end = v.multi;
  node.classList.remove('bump');
  if (!from || reducedMotion.matches) { node.textContent = v.wins ? factorText(end) : end.toFixed(2)+'×'; return; }
  node.classList.add('bump');
  var start = performance.now();
  function tick(now) {
    var t = Math.min(1, Math.max(0, (now-start)/350));
    node.textContent = (from+(end-from)*(1-Math.pow(1-t,3))).toFixed(2)+'×';
    if (t < 1) requestAnimationFrame(tick); else node.textContent = factorText(end);
  }
  requestAnimationFrame(tick);
}
function paintRow(list, v) {
  list.textContent = '';
  [v.start].concat(v.trace).forEach(function(card) {
    var mini = el('div','mini'), face = el('div','tiny');
    pokerFace(face,card);
    var value = card.factor, cls = 'factor', caption;
    if (value === undefined) {
      cls += ' neutral'; caption = card.choice === 'skip' ? '跳过' : '首牌';
    } else {
      if (!value) cls += ' loss';
      caption = '×' + factorNumber(value);
    }
    mini.appendChild(face);
    mini.appendChild(el('span',cls,caption));
    list.appendChild(mini);
  });
  list.scrollLeft = list.scrollWidth;
}
function trail(v) { paintRow($('pathCards'),v); }
function gameControls() {
  var locked = busy || gamePending || !hand || !state;
  var waiting = locked || finished;
  $('classic').checked = classicMode;
  $('classic').disabled = locked || !!hand.stake || hand.disabled;
  // 结算和发牌期间只预览下一局的按钮，避免沿用上一张牌的赔率。
  var rank = hand && hand.view ? hand.view.card.rank : null;
  var dual = classicMode && rank !== 1 && rank !== 13;
  var keys = dual ? ['ge',null,'le'] : ['high','same','low'];
  if (!rank) {
    guesses.forEach(function (btn,i) {
      btn.hidden = !keys[i];
      btn.querySelector('strong').textContent = labels[keys[i]] || '';
      btn.querySelector('small').textContent = '';
      delete btn.dataset.choice;
    });
  }
  guesses.forEach(function (b) { b.disabled = true; });
  $('swapCard').disabled = $('take').disabled = $('pick').disabled = waiting;
  $('gameBets').querySelectorAll('button').forEach(function (b) {
    b.disabled = waiting || !!hand.stake || Number(b.value)>Number(state.coins);
    b.setAttribute('aria-pressed', String(Number(b.value) === gameBet));
  });
  if (waiting) return;
  var v = hand.view, active = hand.stake > 0;
  var bet = active ? hand.stake : gameBet, q = v.options[bet];
  var poor = !active && Number(state.coins)<bet;
  $('take').hidden = !active;
  $('chipRow').hidden = active;
  $('pick').hidden = active;
  $('pick').disabled = active || hand.disabled;
  $('take').disabled = !active;
  $('takeValue').textContent = '领取 '+money(v.amount);
  $('swapCard').disabled = v.skips >= 52 || hand.disabled;
  $('swapCard').textContent = '↻ 跳过 '+(52-v.skips);
  $('swapCard').setAttribute('aria-label','跳过本张，剩余 '+(52-v.skips)+' 次');
  hiloLimit = v.limit; setLimit();
  var canGuess = false;
  guesses.forEach(function (btn,i) {
    var side = keys[i], offer = q[side];
    btn.hidden = !offer;
    if (!offer) return;
    btn.dataset.choice = side;
    btn.querySelector('strong').textContent = labels[side];
    var odds = (offer.count * 100 / 13).toFixed(2)+'%';
    btn.querySelector('small').textContent = offer.allowed ? odds+' · '+factorText(offer.factor) : '超出上限';
    btn.disabled = poor || !offer.allowed || hand.disabled;
    if (offer.allowed) canGuess = true;
  });
  var msg = active ? '本局下注本金 '+bet+' · 继续或领取' : '选择方向下注';
  if (!canGuess) msg = active ? '请领取或跳过' : '请换牌或调整本金';
  if (poor) msg = '余额不足，最低 '+hand.bets[0]+' 金币';
  if (hand.disabled) msg = '游戏已停用，请领取剩余奖金';
  gameText(msg);
}
function setChips(data) {
  if (data.stake) gameBet = data.stake;
  else if (!data.bets.includes(gameBet) || Number(data.coins) < gameBet) gameBet = data.bets[0];
  gameChips('gameBets',data.bets,gameBet,true,function (n) { gameBet = n; gameControls(); });
}
function deal(data) {
  hand = data; finished = false;
  if (data.stake) classicMode = data.view.classic;
  $('finish').hidden = $('newRound').hidden = true;
  $('felt').className = 'felt';
  $('hole').classList.remove('open');
  pokerFace($('hole'), null);
  pokerFace($('shown'), data.view.card);
  setChips(data); trail(data.view); score(data.view);
  $('hilo').classList.add('dealing');
  gamePending = false;
  if (state) { state.coins = data.coins; renderTop(); }
}
function endRound(data) {
  var ev = data.event, lost = ev.kind === 'loss';
  hand = data; finished = true; trail(ev);
  recordHiloResult(ev);
  $('finish').className = lost ? 'round-result lost' : 'round-result';
  $('finishTitle').textContent = lost ? '本局结束' : ev.kind === 'auto' ? '已自动领取' : '已领取';
  $('finishAmount').textContent = lost ? '×0' : money(ev.paid)+' 金币';
  $('finishDetail').textContent = '本金 '+ev.stake+'  ·  连中 '+ev.wins+' 张'+(lost ? '' : '  ·  '+factorText(ev.multi));
  $('finish').hidden = false;
  $('newRound').hidden = false;
  $('newRound').textContent = data.disabled ? '返回卡牌' : '下一局';
  $('chipRow').hidden = $('take').hidden = true;
  $('pick').hidden = true;
  if (!lost) celebrate(true);
  gamePending = false; state.coins = data.coins; renderTop();
}
async function reveal(data) {
  var ev = data.event, loss = ev.kind === 'loss';
  pokerFace($('hole'), ev.card);
  $('hole').classList.add('open');
  await sleep(reducedMotion.matches ? 0 : 440);
  state.coins = data.coins; renderTop();
  trail(ev);
  if (loss) {
    $('felt').classList.add('miss'); gameText('猜错了','lose');
    score(ev);
  } else {
    $('felt').classList.add('paid'); score(ev,hand.view.multi);
    gameText('连中 '+ev.wins+' 张','win');
    celebrate(false);
  }
  await sleep(reducedMotion.matches ? 420 : 740);
  if (ev.kind === 'win') deal(data); else endRound(data);
}
async function gameRequest(action, value) {
  action = action || 'state';
  if (gamePending || page !== 'hilo') return;
  var body = { game:'hilo', action:action, keep:$('keepCard').checked };
  if (action !== 'state') {
    if (!hand || !state || busy || finished) return;
    body.round = hand.round;
    if (action === 'play') { body.choice = value; body.bet = hand.stake || gameBet; body.classic = classicMode; }
    if (action === 'swap' && value !== undefined) body.pick = value;
  }
  gamePending = true;
  $('gameRetry').hidden = true;
  if (!hand) $('swapCard').textContent = '跳过';
  $('hilo').classList.remove('dealing');
  gameText(action === 'play' ? '翻牌中…' : action === 'cashout' ? '结算中…' : '正在发牌…');
  gameControls(); if (state) renderTop();
  var controller = new AbortController();
  var timeout = setTimeout(function () { controller.abort(); },35000);
  try {
    var data = await call('game',body,controller.signal);
    if (!data.ok) {
      if (data.invalid) return;
      if (data.imageUnavailable && hand && action !== 'state') {
        gamePending = false; renderTop();
        gameText(data.error || '取图失败，请重试','lose');
        return;
      }
      throw new Error(data.error || '同步失败');
    }
    if (data.stale || action === 'state' || (action === 'swap' && data.event.kind === 'swap')) {
      deal(data);
      if (data.stale) toast('已同步最新一局，未重复扣款');
    } else if (action === 'cashout' || action === 'swap') {
      endRound(data);
    } else await reveal(data);
  } catch (err) {
    hand = null; gamePending = false;
    if (state) renderTop();
    gameText(err.name === 'AbortError' || err instanceof TypeError ? '网络异常，请同步' : err.message);
    $('gameRetry').hidden = false;
  } finally {
    clearTimeout(timeout);
    guesses.forEach(function (b) { b.classList.remove('chosen'); });
  }
}
guesses.forEach(function (b) {
  b.onclick = function () {
    if (b.disabled || gamePending) return;
    b.classList.add('chosen'); gameRequest('play',b.dataset.choice);
  };
});
$('swapCard').onclick = function () { gameRequest('swap'); };
$('take').onclick = function () { gameRequest('cashout'); };
$('gameRetry').onclick = function () { gameRequest(); };
$('newRound').onclick = function () {
  if (hand.disabled) { setPage('48'); return; }
  finished = false; hand = null;
  $('finish').hidden = $('newRound').hidden = true;
  $('chipRow').hidden = false;
  $('pathCards').textContent = '';
  $('hole').classList.remove('open');
  pokerFace($('shown'), null); pokerFace($('hole'), null);
  score({wins:0,multi:1});
  gameRequest();
};
$('keepCard').onchange = function () { savePref('keep',this.checked); };
$('classic').onchange = function () {
  if (!this.disabled) classicMode = this.checked;
  gameControls();
};
var sheetButton = null, historyPage = null, historySeq = 0;
function appendHistory(box, key, r) {
  if (key === 'sense') {
    box.appendChild(senseCard(r));
    return;
  }
  var item = el('section','past-game');
  var line = el('div','round-line',r.wins+' 连中');
  line.appendChild(el('small','','本金 '+r.stake+' · '+factorText(r.multi)));
  line.appendChild(el('b',r.paid ? '' : 'loss','领取 '+money(r.paid)));
  var row = el('div','mini-row'); row.tabIndex = 0;
  item.append(line,row); box.appendChild(item);
  paintRow(row,r);
}
async function loadHistory() {
  var key = page, seq = ++historySeq, box = $('recent'), more = $('moreGames');
  var controller = new AbortController(), timer = setTimeout(function () { controller.abort(); },15000);
  more.hidden = false; more.disabled = true; more.textContent = '加载中…';
  try {
    var data = await call('game',{game:key,action:'history',before:historyPage},controller.signal);
    if (seq !== historySeq || key !== page) return;
    if (!data.ok) throw new Error(data.error);
    data.history.forEach(function (r) { appendHistory(box,key,r); });
    if (!box.childElementCount) box.appendChild(el('div','history-empty','暂无已结算的游戏'));
    historyPage = data.before;
    more.hidden = !historyPage; more.textContent = '查看更多';
  } catch (err) {
    if (seq === historySeq) more.textContent = '加载失败，点此重试';
  } finally {
    clearTimeout(timer);
    if (seq === historySeq) more.disabled = false;
  }
}

var hiloLimit = '—';
function setLimit() { var n = $('limitCoins'); if (n) n.textContent = hiloLimit; }
var SHEETS = {
  hilo: { title: 'Hi-Lo 玩法', items: function () { return [
    '首次猜牌选择下注本金',
    '每次在标准扑克牌（52张牌）中有放回地抽取下一张牌，A最小，K最大',
    '根据上一张牌猜，下一张牌比它高、等或低（经典双选模式只有高或同、低或同），猜对根据倍率翻倍奖金，猜错全部清零',
    '任意一轮都可选择领取或继续猜',
    '根据两侧牌数（命中率）计算倍率（如猜高，则倍率为13/(13-x)），首轮倍率×0.99，即总返还率为99%，庄家优势为1%',
    '每局上限<span id="limitCoins">—</span> 金币',
    '<b>自选首牌</b> 页面上方自选首牌，倍率不变',
    '<b>经典双选</b> 只有高或同、低或同两个选项，A和K仍可单猜同点',
    '<b>保留首牌</b> 下一局沿用本局首次下注时的牌'
  ]; } },
  sense: { title: '猜情愫玩法', items: function () { return [
      '本游戏配合群中抽卡进行，玩法为猜下次抽到卡的情愫值',
      '“猜小”模式中，下次抽到的卡情愫小于（不包括等于）下注情愫判胜；“猜大”模式中，下次抽到的卡情愫大于下注情愫判胜',
      '48、地偶分别下注，结束后回到此界面领取或结束可进行下一轮游戏',
      '群中抽卡情愫范围为1～101%，本游戏下注只支持2～100%，倍率为101/x（猜小）或101/(101-x)（猜大），庄家优势1%',
      '群中抽卡许愿成功的情况情愫+10%，本游戏中不计入此附加情愫',
    '<b>提示</b> 当一个成员已有100%情愫卡时，群中抽卡范围将变为1～成员最高情愫+15%，猜大胜率会有些许增高，本游戏未考虑这一影响'
  ]; } },
  keno: { title: '猜卡面（Keno）玩法', items: function () {
    var pool = kenoData && kenoData.pool;
    var limit = pool && Number.isInteger(pool.limit) ? '，当前最多' + pool.limit + '人' : '';
    return [
      '本游戏配合群中抽卡进行，玩法为猜下<b>五</b>次抽到的卡面成员（仅48）',
    '可以猜期数、队伍两类选项，多选时满足同类任意一项即可；两类同时选时须都满足，留空的一类不限',
    '每抽符合人数须少于总人数的1/4' + limit,
    '根据每抽命中率计算五抽中命中1～5次的概率。各档权重依次为1、4、12、40、100，零中不返还。倍率为0.99×权重/Σ（命中概率×权重）',
    '<b>提示</b> ，每抽命中率按下注当天的UP锁定，跨天不变，如果符合成员中包括UP，请尽量当天抽完，否则第二天返还率会减少'
  ]; } },
  pair: { title: '组合选择' }, pick: { title: '自选首牌' }, history: { title: '游戏历史' }
};
function showSheet(kind,button) {
  sheetButton = button;
  var sheet = $('gameRules').querySelector('.game-rules');
  sheet.classList.toggle('history',kind==='history');
  $('pickOptions').hidden = kind !== 'pick';
  $('pairOptions').hidden = kind !== 'pair';
  $('infoOptions').hidden = !SHEETS[kind].items;
  $('historyOptions').hidden = kind !== 'history';
  $('rulesTitle').textContent = SHEETS[kind].title;
  if (SHEETS[kind].items) {
    var ol = $('infoOptions'); ol.textContent = '';
    SHEETS[kind].items().forEach(function (html) { var li = el('li'); li.innerHTML = html; ol.appendChild(li); });
    setLimit();
  }
  $('gameRules').hidden = false;
  sheet.scrollTop = 0;
  $('closeRules').focus({preventScroll:true});
  if (kind === 'history') {
    $('rulesTitle').textContent = (page === 'sense' ? '猜情愫' : 'Hi-Lo') + ' · 游戏历史';
    historyPage = null;
    var box = $('recent'); box.textContent = '';
    box.classList.toggle('sense-history',page === 'sense');
    if (page === 'sense' && senseData) {
      Object.values(senseData.tickets).filter(function (t) { return t.card; })
        .sort(function (a,b) { return b.card.drawn - a.card.drawn; })
        .forEach(function (t) { appendHistory(box,'sense',t); });
    }
    loadHistory();
  }
}
$('moreGames').onclick = loadHistory;
$('showHistory').onclick = function () { showSheet('history',this); };
$('showRules').onclick = function () { showSheet(page,this); };
$('pick').onclick = function () { showSheet('pick',this); };
for (let rank=1; rank<=13; rank++) {
  suits.forEach(function (suit,si) {
    var btn = el('button',si%2 ? 'red-suit' : '',ranks[rank]+suit);
    btn.onclick = function () { closeGameRules(); gameRequest('swap',4*(rank-1)+si); };
    $('pickOptions').appendChild(btn);
  });
}

function closeGameRules() {
  historySeq++;
  $('gameRules').hidden = true;
  if (sheetButton) sheetButton.focus({preventScroll:true});
}
$('closeRules').onclick = closeGameRules;
$('gameRules').onclick = function (e) { if (e.target === this) closeGameRules(); };
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape' && !$('gameRules').hidden) closeGameRules();
});

function renderMain() {
  markNav();
  var playing = page === 'hilo';
  document.body.classList.toggle('playing', playing);
  $('panel').classList.toggle('playing', playing);
  var game = gamePages[page];
  $('gameTools').hidden = !game;
  $('gameRefresh').hidden = playing;
  $('kenoRandom').hidden = $('kenoRepeat').hidden = page !== 'keno';
  $('gameTools').classList.toggle('keno-tools',page === 'keno');
  $('showHistory').hidden = !game || !game.history;
  $('pick').hidden = !playing || finished || !!(hand && hand.stake);
  Object.keys(gamePages).forEach(function (key) { $(key).hidden = key !== page; });
}
function setPage(p) {
  if (p === page) return;
  if (gamePending || busy) { toast('正在处理，请稍候'); return; }
  if (!gamePages[p]) { goPage(p); return; }   // 卡牌在单独的页面
  if (p === 'hilo') {
    hand = null; finished = false; classicMode = false;
    $('finish').hidden = $('take').hidden = $('newRound').hidden = true;
    $('chipRow').hidden = false;
    $('hilo').classList.remove('dealing');
    $('pathCards').textContent = '';
    $('hole').classList.remove('open');
    score({wins:0,multi:1});
    pokerFace($('hole'), null); pokerFace($('shown'), null);
  }
  history.replaceState(null, '', location.pathname + location.search + '#' + p);
  if (p === 'sense') senseData = null;
  if (p === 'keno') kenoData = null;
  page = p;
  window.scrollTo(0, 0);
  renderMain();
  gamePages[p].refresh('state');
}
function applyState(d) {
  state = d;
  renderGameMenu();
  renderTop();
}
hooks.pending = function () { return gamePending; };
hooks.top = function () {
  if (!gamePages[page]) return;
  $('gameRefresh').disabled = busy || gamePending;
  $('gameRefresh').classList.toggle('syncing',gamePending);
  $('showHistory').disabled = gamePending;
  gamePages[page].controls();
};
hooks.apply = applyState;
hooks.setPage = setPage;
call('state?lite=1').then(function (d) {
  if (!d.ok) { if (!d.invalid) showFatal(d.error); return; }
  applyState(d);
  var keys = (d.games || []).map(function (g) { return g.key; }).filter(function (k) { return gamePages[k]; });
  var key = location.hash.slice(1);
  if (!keys.length) { location.replace('../w/' + token); return; }
  setPage(keys.indexOf(key) >= 0 ? key : keys[0]);
}).catch(function () { toast('网络错误'); });
window.addEventListener('hashchange', function () {
  var key = location.hash.slice(1);
  if (gamePages[key]) setPage(key);
});
})();
