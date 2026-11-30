import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { createServer } from 'vite';

async function withResultCard(result, verify) {
  const vite = await createServer({
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  });
  let tree;
  try {
    const { ResultCard } = await vite.ssrLoadModule('/src/App.jsx');
    await act(async () => {
      tree = TestRenderer.create(React.createElement(ResultCard, { result }));
    });
    const text = JSON.stringify(tree.toJSON());
    verify(text, tree);
  } finally {
    if (tree) await act(async () => tree.unmount());
    await vite.close();
  }
}

test('recommendation shows exact IDs, price, rationale and issues', async () => {
  await withResultCard(
    {
      outcome_type: 'recommendation',
      destination: 'Стамбул',
      decision_rationale: 'Выбраны FL-102 и HT-045.',
      recommended_flight_id: 'FL-102',
      recommended_hotel_id: 'HT-045',
      estimated_total_price_rub: 130500,
      price_breakdown: { flight: 74200, hotel: 56300 },
      issues: ['CHILD_PRICE_NOT_AVAILABLE'],
      applied_rules: ['BUDGET_TOTAL'],
    },
    (text) => {
      assert.match(text, /Рекомендация/);
      assert.match(text, /FL-102/);
      assert.match(text, /HT-045/);
      assert.match(text, /130\s500/);
      assert.match(text, /CHILD_PRICE_NOT_AVAILABLE/);
      assert.doesNotMatch(text, /Оплатить|Забронировать/);
    },
  );
});

test('info answer exposes its actual policy sources', async () => {
  await withResultCard(
    {
      outcome_type: 'info',
      answer: 'Бесплатная отмена зависит от условий отеля.',
      sources: [
        {
          document: '01_booking_rules.md',
          section: 'Отмена',
          text: 'Правило отмены',
          score: 2,
        },
      ],
    },
    (text) => {
      assert.match(text, /Справка/);
      assert.match(text, /01_booking_rules.md/);
      assert.match(text, /Правило отмены/);
    },
  );
});
