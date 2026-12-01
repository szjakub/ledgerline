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

// Keep the scroll position when a form posts and the same page comes back.
var queue = document.querySelector('.queue');
document.addEventListener('submit', function (e) {
  if (e.target.method !== 'post') return;
  try {
    sessionStorage.setItem('scroll', JSON.stringify({path: location.pathname, y: scrollY, q: queue ? queue.scrollTop : 0}));
  } catch (err) {}
});
try {
  var saved = JSON.parse(sessionStorage.getItem('scroll'));
  sessionStorage.removeItem('scroll');
  if (saved && saved.path === location.pathname) {
    if (queue) queue.scrollTop = saved.q;
    scrollTo(0, saved.y);
  }
} catch (err) {}
