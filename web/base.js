/* 所有页面共用的小工具 */
var DEFAULT_AVATAR = 'data:image/svg+xml;utf8,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400"><rect width="300" height="400" fill="#d9dce3"/>' +
  '<circle cx="150" cy="150" r="58" fill="#aeb4c1"/><path d="M40 400c0-82 49-132 110-132s110 50 110 132z" fill="#aeb4c1"/></svg>');
var $ = function (id) { return document.getElementById(id); };
var toastTimer = null;
function toast(msg) {
  var t = $('toast'); t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(function () { t.classList.remove('on'); }, 2200);
}
function el(tag, cls, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
