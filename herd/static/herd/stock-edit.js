for (const input of document.querySelectorAll('input[data-package-size]')) {
  const total = input.closest('fieldset').querySelector('[data-stock-total]');
  const original = total.textContent;
  const update = () => {
    const quantity = input.valueAsNumber * Number(input.dataset.packageSize);
    total.textContent = Number.isFinite(quantity)
      ? quantity.toLocaleString(undefined, { maximumFractionDigits: 2, useGrouping: false })
      : original;
  };
  input.addEventListener('input', update);
  if (input.value) update();
}
