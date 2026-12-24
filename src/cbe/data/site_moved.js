// `cbe site` old addresses, on the site of an updated run. When the #anchor in the address is not on
// this page, go to the page that has it: its row in search-index.js (window.CBE_SITE_INDEX), or, for a
// unit that is gone, moved-symbols.js: window.CBE_SITE_MOVED {old anchor: href} when one unit explains all
// that is left of it, window.CBE_SITE_SPLIT {old anchor: [{href, label}]} when several do; those are listed
// at the top of the page. A page that is gone holds a link to its successor (#pf-moved-to), used when the
// anchor says nothing better.
(function () {
  var root = document.body.getAttribute('data-root') || '', note = null;
  var PLACE = /^(?:index|pages\/[^\/\\:?#%\s]+)\.html#u-[0-9a-f]+$/;  // a unit on a page of this site, nothing else
  function row(table, anchor) {
    return table && Object.prototype.hasOwnProperty.call(table, anchor) ? table[anchor] : null;
  }
  function place(href) { return typeof href === 'string' && PLACE.test(href) ? root + href : null; }
  function find(anchor) {
    var rows = window.CBE_SITE_INDEX || [], end = '#' + anchor;
    for (var i = 0; i < rows.length; i++) if (rows[i][2].slice(-end.length) === end) return root + rows[i][2];
    return place(row(window.CBE_SITE_MOVED, anchor));
  }
  function link(href, text) {
    var a = document.createElement('a');
    a.href = href; a.textContent = text;
    return a;
  }
  function say(text, more) {
    var main = document.querySelector('main'), p = document.createElement('p');
    if (!main) return;
    if (note && note.parentNode) note.parentNode.removeChild(note);
    note = document.createElement('div');
    note.className = 'pf-moved'; p.textContent = text;
    note.appendChild(p); note.appendChild(more); main.insertBefore(note, main.firstChild);
  }
  function choose(anchor) {
    var places = row(window.CBE_SITE_SPLIT, anchor), list = document.createElement('ul'), count = 0;
    for (var i = 0; Array.isArray(places) && i < places.length; i++) {
      var href = places[i] && place(places[i].href);
      if (!href) continue;
      var item = document.createElement('li');
      item.appendChild(link(href, String(places[i].label))); list.appendChild(item); count++;
    }
    if (!count) return false;
    say('The group this address named was divided. Its parts are now here:', list);
    if (note && note.scrollIntoView) note.scrollIntoView();
    return true;
  }
  function go() {
    var anchor = location.hash.slice(1), page = document.getElementById('pf-moved-to');
    if (anchor && document.getElementById(anchor)) return;
    var href = anchor && find(anchor);
    if (!href && anchor && choose(anchor)) return;
    href = href || (page && page.getAttribute('href'));
    if (!href) return;
    if (!page && !document.getElementById(href.split('#')[1])) say('This part moved:', link(href, 'open its new place'));
    location.replace(href);
  }
  go();
  window.addEventListener('hashchange', go);
})();
