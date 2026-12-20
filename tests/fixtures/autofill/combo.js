// A stand-in for React Select / Ashby comboboxes in the fixtures: options
// show on ArrowDown or typing, a click on one sets the value. Not workgraph code.
document.querySelectorAll('input[role=combobox]').forEach(function (inp) {
  var opts = JSON.parse(inp.getAttribute('data-options') || '[]');
  var async = inp.hasAttribute('data-async');
  var menu = null;
  function close() { if (menu) { menu.remove(); menu = null; } }
  function open(filter) {
    close();
    var list = async ? (filter ? opts : []) : opts.filter(function (o) {
      return !filter || o.toLowerCase().indexOf(filter.toLowerCase()) >= 0; });
    menu = document.createElement('div');
    menu.setAttribute('role', 'listbox');
    list.forEach(function (o, n) {
      var d = document.createElement('div');
      d.setAttribute('role', 'option');
      if (inp.id) d.id = 'react-select-' + inp.id + '-option-' + n;
      d.textContent = o;
      d.addEventListener('click', function () { inp.value = o; inp.setAttribute('data-picked', o); close(); });
      menu.appendChild(d);
    });
    inp.parentElement.appendChild(menu);
  }
  var onMouseUp = inp.getAttribute('data-open-on') === 'mouseup';  // like Greenhouse
  if (onMouseUp) {
    inp.closest('[class*=control]').addEventListener('mouseup', function () { open(''); });
  }
  inp.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown' && !onMouseUp) open('');
    if (e.key === 'Escape') close();
  });
  inp.addEventListener('input', function () { open(inp.value); });
});

// Ashby's Yes/No buttons: a click presses one (the real page also sets a hidden box)
document.querySelectorAll('button[data-option]').forEach(function (b) {
  b.addEventListener('click', function (e) {
    e.preventDefault();
    b.parentElement.querySelectorAll('button[data-option]').forEach(function (x) {
      x.setAttribute('aria-pressed', String(x === b));
    });
  });
});
