// Copy buttons: copy the panel's text area, or its labelled fields as "Label: value" lines.
document.addEventListener('click', function (e) {
  var button = e.target.closest('[data-copy]');
  if (!button) return;
  var panel = button.closest('.pn');
  var area = panel.querySelector('textarea');
  var text = area ? area.value : Array.from(panel.querySelectorAll('label')).map(function (l) {
    return l.firstChild.textContent.trim() + ': ' + l.querySelector('input, select').value;
  }).join('\n');
  var say = function (m) { panel.querySelector('.cpm').textContent = m; };
  if (!navigator.clipboard) return say('Select the text and copy it manually');
  navigator.clipboard.writeText(text).then(function () { say('Copied'); },
    function () { say('Select the text and copy it manually'); });
});

// The account manager filter applies as soon as a name is picked.
var filter = document.getElementById('am');
if (filter) filter.addEventListener('change', function () { filter.form.submit(); });

// Keep the queue where it was after picking a renewal, and the page too after a form post.
var queue = document.querySelector('.queue');
function remember(y) {
  try {
    sessionStorage.setItem('scroll', JSON.stringify({path: location.pathname, y: y, q: queue ? queue.scrollTop : 0}));
  } catch (err) {}
}
document.addEventListener('submit', function (e) { if (e.target.method === 'post') remember(scrollY); });
document.addEventListener('click', function (e) { if (e.target.closest('.qr')) remember(null); });
try {
  var saved = JSON.parse(sessionStorage.getItem('scroll'));
  sessionStorage.removeItem('scroll');
  if (saved && saved.path === location.pathname) {
    if (queue) queue.scrollTop = saved.q;
    if (saved.y !== null) scrollTo(0, saved.y);
  }
} catch (err) {}
