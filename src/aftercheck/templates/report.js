for (const figure of document.querySelectorAll('[data-compare]')) {
  const range = figure.querySelector('input[type=range]');
  const move = () => {
    figure.style.setProperty('--at', `${range.value}%`);
    range.setAttribute('aria-valuetext', `${range.value}% before, ${100 - range.value}% after`);
  };
  range.addEventListener('input', move);
  move();
  const marks = figure.querySelector('input[type=checkbox]');
  marks.addEventListener('change', () => figure.classList.toggle('no-marks', !marks.checked));
}
