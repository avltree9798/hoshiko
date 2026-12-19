"use strict";
document.addEventListener('click', event => {
  const open=event.target.closest('[data-open-dialog]');
  if(open)document.getElementById(open.dataset.openDialog)?.showModal();
  const close=event.target.closest('[data-close-dialog]');
  if(close)close.closest('dialog')?.close();
});
