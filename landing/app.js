'use strict';
const cases = [
  ['подготовить презентацию', 'Написать заголовок первого слайда.'],
  ['купить подарок', 'Посмотреть две идеи подарков.'],
  ['собрать портфолио', 'Выбрать один проект для портфолио.']
];
const buttons = document.querySelectorAll('[data-case]');
for (const button of buttons) {
  button.addEventListener('click', () => {
    const [task, action] = cases[Number(button.dataset.case)];
    for (const other of buttons) other.setAttribute('aria-pressed', String(other === button));
    document.querySelector('#request').textContent = '«Напомни завтра в 18:00 ' + task + '».';
    document.querySelector('#step').textContent = action;
  });
}
function openSection() {
  if (location.hash === '#data' || location.hash === '#beta') {
    const section = document.getElementById(location.hash.slice(1));
    section.open = true;
    section.scrollIntoView();
  }
}
window.addEventListener('hashchange', openSection);
for (const link of document.querySelectorAll('a[href="#data"],a[href="#beta"]')) {
  link.addEventListener('click', () => {if (link.hash === location.hash) openSection();});
}
openSection();
// No user identifiers. Only these four fixed campaign names may be forwarded.
const source = new URLSearchParams(location.search).get('utm_source');
if (['productradar', 'telegram', 'university', 'test'].includes(source)) {
  for (const link of document.querySelectorAll('a.cta, a.bot')) link.search = '?start=' + source;
}
