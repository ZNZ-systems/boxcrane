const phases = document.querySelector('.segments');
const bars = [...document.querySelectorAll('.bar')];
phases.hidden = false;
[...phases.children].forEach((button, phase) => {
  button.addEventListener('click', () => {
    phases.querySelector('[aria-pressed="true"]').setAttribute('aria-pressed', 'false');
    button.setAttribute('aria-pressed', 'true');
    const times = bars.map(bar => Number(bar.dataset.seconds.split(' ')[phase]));
    const longest = Math.max(...times);
    bars.forEach((bar, index) => {
      bar.children[1].textContent = times[index].toFixed(2) + ' s';
      bar.querySelector('i').style.setProperty('--size', (times[index] / longest * 100) + '%');
    });
  });
});

document.querySelectorAll('.copy').forEach(button => {
  const code = button.closest('.snippet').querySelector('code');
  let timer;
  button.hidden = false;
  button.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(code.textContent);
      button.textContent = 'Copied';
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(code);
      button.textContent = 'Selected';
    }
    clearTimeout(timer);
    timer = setTimeout(() => { button.textContent = 'Copy'; }, 1800);
  });
});
