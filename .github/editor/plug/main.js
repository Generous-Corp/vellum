createCol('page', '');
setFlex('page', 'flex_grow', 1);
setBackground('page', '#102030');
['#c83232', '#32c832', '#3232c8', '#c8c832'].forEach(function (colour, i) {
  createCol('row' + i, 'page');
  setFlex('row' + i, 'flex_grow', 1);
  setBackground('row' + i, colour);
});
createLabel('text', 'untouched ubuntu', 'page');
layout();
