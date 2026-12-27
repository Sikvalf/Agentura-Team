import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import TestRenderer, { act } from 'react-test-renderer';
import { createServer } from 'vite';

async function withComponent(component, props, verify) {
  const vite = await createServer({
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  });
  let tree;
  try {
    const exports = await vite.ssrLoadModule('/src/App.jsx');
    await act(async () => {
      tree = TestRenderer.create(React.createElement(exports[component], props));
    });
    const text = JSON.stringify(tree.toJSON());
    verify(text, tree);
  } finally {
    if (tree) await act(async () => tree.unmount());
    await vite.close();
  }
}

function withResultCard(result, verify) {
  return withComponent('ResultCard', { result }, verify);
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

test('planner selects the profile group and keeps engine diagnostics out of the user view', async (context) => {
  context.mock.method(globalThis, 'fetch', async (url) => {
    if (url === '/api/v1/meta') {
      return {
        ok: true,
        json: async () => ({
          llm_configured: true,
          group_details: [{ group_id: 'G-0002', destination: 'DXB' }],
          starter_prompts: ['Подбери поездку'],
        }),
      };
    }
    assert.equal(url, '/api/v1/sessions');
    return { ok: true, json: async () => ({ sessions: [] }) };
  });
  await withComponent(
    'TravelPlanner',
    {
      user: { id: 'account', role: 'traveler', display_name: 'Анна', default_group_id: 'G-0002' },
    },
    (text, tree) => {
      assert.match(text, /G-0002/);
      assert.doesNotMatch(text, /GigaChat|Администрирование/);
      assert.match(text, /Подбери поездку/);
      assert.equal(tree.root.findByType('select').props.value, 'G-0002');
      assert.ok(
        tree.root.findAllByType('option').some((option) => option.props.value === 'G-0002'),
      );
    },
  );
});

test('a conditional plan is shown as requiring a budget increase', async () => {
  await withResultCard(
    {
      outcome_type: 'recommendation',
      destination: 'AYT',
      estimated_total_price_rub: 128005,
      budget_rub: 120000,
      budget_condition: { minimum_budget_rub: 128005, increase_rub: 8005 },
      recommended_flight_id: 'FL-412',
      recommended_hotel_id: 'HT-301',
    },
    (text) => {
      assert.match(text, /Условная рекомендация/);
      assert.match(text, /Цена при повышении бюджета/);
      assert.match(text, /128\s005/);
      assert.match(text, /FL-412/);
      assert.match(text, /HT-301/);
    },
  );
});

test('admin distinguishes pending, complete and partial GigaChat costs', async () => {
  const vite = await createServer({
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  });
  let tree;
  try {
    const { RunCosts } = await vite.ssrLoadModule('/src/Admin.jsx');
    const row = {
      accepted_at: '2026-01-01T00:00:00Z',
      model: 'GigaChat-2-Max',
      estimated_tokens: 1000,
      estimated_rub: '0.65',
      calls: 2,
      reported_calls: 2,
      known_tokens: 1200,
    };
    const rows = [
      { ...row, run_id: 'a', pending: true },
      { ...row, run_id: 'b', final_rub: '0.78' },
      { ...row, run_id: 'c', reported_calls: 1, known_rub: '0.26' },
      { ...row, run_id: 'd', reported_calls: 0, known_rub: '0' },
    ];
    await act(async () => {
      tree = TestRenderer.create(React.createElement(RunCosts, { rows }));
    });
    const text = JSON.stringify(tree.toJSON());
    for (const value of ['0,65', 'В обработке', '0,78', 'От 0,26', 'Расход неизвестен']) {
      assert.ok(text.includes(value), value);
    }
  } finally {
    if (tree) await act(async () => tree.unmount());
    await vite.close();
  }
});
