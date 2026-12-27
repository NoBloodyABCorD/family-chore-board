// The start page suggests this device's time zone and shows a picked color beside the name. It works without this too.
(function () {
  var zone = document.querySelector('[name=timezone]');
  if (!zone.value) {
    try { zone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { /* a parent picks it */ }
  }
  document.addEventListener('change', function (event) {
    if (event.target.name === 'child_color') event.target.parentNode.className = 'steprow short tint ' + event.target.value;
  });
})();
