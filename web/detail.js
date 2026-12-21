(function () {
// 页面地址形如 /d/<token>/<type>/<id>（type：0=48，1=地偶）：相对路径前缀由这里推出，兼容反向代理带前缀的情况
var segs = location.pathname.split('/').filter(Boolean);
var wid = decodeURIComponent(segs.pop()), type = segs.pop(), token = segs.pop();
var API = '../../../api/' + token + '/';
var HOME = '../../../w/' + token;

// 返回：优先回到上一页，没有历史记录时回主页
$('back').href = HOME;
$('back').onclick = function (e) { if (history.length > 1) { e.preventDefault(); history.back(); } };

function showFatal(msg) {
  $('app').hidden = true;
  var f = $('fatal'); f.hidden = false;
  f.textContent = msg || '加载失败';
}

// 顶部卡片：与主页相同的样式，地偶 1:1、48 3:4
function makeCard(c) {
  var d = el('div', 'c' + (c.card_type === 1 ? ' sq' : ''));
  var ph = el('div', 'ph');
  var img = el('img'); img.alt = ''; img.setAttribute('referrerpolicy', 'no-referrer');
  img.onerror = function () { img.onerror = null; img.src = DEFAULT_AVATAR; };
  img.src = (c.card_type === 1 ? c.img : '../../../img/' + encodeURIComponent(c.wife_id)) || DEFAULT_AVATAR;
  ph.appendChild(img);
  var meta = el('div', 'meta');
  meta.appendChild(el('div', 'n', c.name));
  d.appendChild(ph); d.appendChild(meta);
  return d;
}

function render(d) {
  var c = d.card;
  $('card').textContent = ''; $('card').appendChild(makeCard(c));
  $('nm').textContent = c.name;
  var lines = $('lines'); lines.textContent = '';
  c.lines.forEach(function (x) {                       // 地偶显示地区、团体；48 显示队伍、期数
    var info = el('div', 'info');
    info.appendChild(el('div', 'lab', x.lab));
    info.appendChild(el('div', 'val', x.val));
    lines.appendChild(info);
  });

  var list = $('list'); list.textContent = '';
  d.rows.forEach(function (r, i) {                     // 每张未兑换的卡一行（同一个人有两张就是两行）
    var row = el('div', 'row' + (i < 3 ? ' r' + (i + 1) : ''));
    row.appendChild(el('div', 'rk', String(i + 1)));
    var av = el('img', 'av'); av.alt = ''; av.loading = 'lazy';
    av.setAttribute('referrerpolicy', 'no-referrer');
    av.onerror = function () { av.onerror = null; av.src = DEFAULT_AVATAR; };
    av.src = r.avatar || DEFAULT_AVATAR;
    var nick = el('div', 'nick' + (r.mine ? ' mine' : ''), r.nick); nick.title = r.nick;
    row.appendChild(av); row.appendChild(nick);
    row.appendChild(el('div', 'sense' + (r.sense >= d.threshold ? ' hi' : ''), r.sense + '%'));
    list.appendChild(row);
  });
  $('empty').hidden = d.rows.length > 0;
}

fetch(API + 'detail?type=' + encodeURIComponent(type) + '&id=' + encodeURIComponent(wid))
  .then(function (r) { return r.json(); })
  .then(function (d) {
    if (!d.ok) { showFatal(d.invalid ? d.error + '，请重新私聊机器人获取兑换链接' : d.error); return; }
    render(d);
  })
  .catch(function () { toast('网络错误'); });
})();
