(function () {
	'use strict';
	const settings = window.halfmoonOrders;
	document.querySelectorAll('[data-product]').forEach(function (button) {
		button.addEventListener('click', function () {
			const body = new URLSearchParams({ action: 'halfmoon_add', product: button.dataset.product });
			fetch(settings.ajax, { method: 'POST', body: body })
				.then(function (response) { return response.json(); })
				.then(function (answer) {
					document.querySelector('[data-basket]').textContent = String(answer.data.count);
				});
		});
	});
})();
