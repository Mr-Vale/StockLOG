const treatment = document.querySelector('[data-treatment]');
if (treatment) {
  const products = JSON.parse(document.getElementById('chemical-stock').textContent);
  const item = treatment.elements.namedItem('item');
  const date = treatment.elements.treatment_date;
  const dose = treatment.elements.dose;
  const doseField = treatment.querySelector('[data-treatment-dose]');
  const stock = treatment.querySelector('[data-treatment-stock]');
  const expired = treatment.querySelector('[data-expired-warning]');
  const overrides = treatment.querySelector('[data-expired-fields]');

  function refresh() {
    const product = products[item.value];
    stock.hidden = !product;
    doseField.hidden = !product || product.recorded_dose;
    dose.disabled = doseField.hidden;
    dose.required = !doseField.hidden;
    for (const cell of stock.querySelectorAll('[data-treatment-value]')) {
      cell.textContent = product?.[cell.dataset.treatmentValue] ?? 'Not recorded';
    }
    expired.hidden = !(product?.expiry && date.value && product.expiry < date.value);
    overrides.hidden = expired.hidden;
    treatment.elements.expired_override.disabled = expired.hidden;
    treatment.elements.override_reason.disabled = expired.hidden;
  }

  item.addEventListener('change', () => {
    dose.value = '';
    treatment.elements.expired_override.checked = false;
    treatment.elements.override_reason.value = '';
    refresh();
  });
  date.addEventListener('change', refresh);
  refresh();
}
