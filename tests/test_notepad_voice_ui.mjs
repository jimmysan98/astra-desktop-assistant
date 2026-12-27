import assert from 'node:assert/strict';
import test from 'node:test';
import { isPCRequest } from '../ui/dashboard/pc_control.mjs';

test('Редактирование Блокнота остаётся локальным до первой записи истории', () => {
  for (const line of [
    'Добавь в Блокноте вторую строку',
    'Добавь блокноте вторую строку',
    'Задача на ПК: добавь в Блокноте вторую строку: Голос работает',
    'Задачи на ПК добавь в Блокноте вторую строку Голос работает',
    'Открой Блокнот и напечатай: Тест Astra',
    'Замени текст в Блокноте на Проверка 123',
    'В Блокноте нажми End, затем Enter и напечатай: Голос работает',
  ]) assert.equal(isPCRequest(line), true, line);
  for (const line of ['На компьютере пропал звук', 'На ПК мало памяти', 'Как добавить строку в Блокноте?']) {
    assert.equal(isPCRequest(line), false, line);
  }
});
