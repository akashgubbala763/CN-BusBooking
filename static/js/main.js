// basic seat click handler (visual only)
document.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('.seat').forEach(function(el) {
    el.addEventListener('click', function() {
      if (el.classList.contains('booked')) return;
      // toggle selection
      el.classList.toggle('selected');
      el.style.background = el.classList.contains('selected') ? '#a5d6a7' : '#e8f0ff';
    });
  });
});
