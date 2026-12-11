document.addEventListener('DOMContentLoaded', function () {
    const selectAll = document.getElementById('bulkSelectAll');
    const count = document.getElementById('bulkDeleteCount');
    const submitButton = document.getElementById('bulkDeleteSubmit');
    const boxes = Array.from(document.querySelectorAll('input.bulk-select'));

    function update() {
        const selected = boxes.filter(function (box) { return box.checked; }).length;
        count.textContent = selected;
        submitButton.disabled = (selected === 0);
        if (selectAll) {
            selectAll.checked = (boxes.length > 0) && (selected === boxes.length);
            selectAll.indeterminate = (selected > 0) && (selected < boxes.length);
        }
    }

    if (selectAll) {
        selectAll.disabled = (boxes.length === 0);
        selectAll.addEventListener('change', function () {
            boxes.forEach(function (box) { box.checked = selectAll.checked; });
            update();
        });
    }
    boxes.forEach(function (box) { box.addEventListener('change', update); });
    update();
});
