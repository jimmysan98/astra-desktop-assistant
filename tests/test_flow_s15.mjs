import test from 'node:test';
import assert from 'node:assert/strict';
import { isExecutablePath, isWebUrl } from '../ui/dashboard/action_targets.mjs';
import { issues, structure, simulate, makeNode, freePosition, MAX_NODES, NODE_WIDTH, NODE_HEIGHT } from '../ui/dashboard/flow_graph.mjs';

test('Commands and graphs accept only a single local executable or an uncredentialed web URL', () => {
  for (const url of ['https://example.org:1234/a?b=c', 'https://пример.рф', 'http://[::1]:8080/']) assert.ok(isWebUrl(url));
  for (const url of ['https:example.org', 'http:///example.org', 'https://@example.org', 'https://a:b@host',
    'https://example.org:99999', 'https://a\\b', 'https://a\nb', 'https://a b', 'file:///a', 'https://%40host']) {
    assert.equal(isWebUrl(url), false, url);
    assert.equal(issues({ nodes: [{ ...makeNode('open_url'), params: { url } }] }).length, 1);
  }
  assert.ok(isExecutablePath('C:\\Program Files\\Тест\\app.exe'));
  assert.ok(!isExecutablePath('notepad.exe'));
  for (const path of ['calc.exe', 'MSPAINT.EXE', 'notepad.exe']) assert.ok(isExecutablePath(path, { systemApps: true }));
  for (const path of ['\\\\server\\share\\x.exe', 'C:\\A\\..\\b.exe', 'C:\\con.exe', 'c:\\a.exe b.exe',
    'c:\\a.exe /x', 'c:\\x.exe & y.exe', 'c:\\x\0z.exe', 'cmd.exe', 'C:app.exe']) {
    assert.equal(issues({ nodes: [{ ...makeNode('launch_app'), params: { path } }] }).length, 1, path);
  }
});

test('Invalid imported parameters cannot become a default app or URL', () => {
  const node = { id: 'a', type: 'action', subtype: 'launch_app', config: { path: 'calc.exe' } };
  const read = (value) => structure({ nodes: [value], edges: [] });
  assert.equal(read(node).nodes[0].params.path, 'calc.exe');
  for (const extra of [{ params: null }, { params: {} }, { config: {} }, { config: { path: 'calc.exe', arguments: ['x'] } },
    { action: 'open_url' }, { error_policy: 'skip' }, { subtype: 'open_url', config: undefined }]) {
    assert.throws(() => read({ ...node, ...extra }));
  }
});

test('Time ranges include boundaries across midnight', () => {
  const node = makeNode('time_range');
  node.params = { start: '22:00', end: '06:00' };
  for (const [hours, minutes, branch] of [[22, 0, true], [0, 0, true], [6, 0, true], [6, 1, false], [12, 0, false]]) {
    const simulation = simulate({ nodes: [node], edges: [] }, 'auto', new Date(2026, 0, 1, hours, minutes));
    assert.equal(simulation.steps[0].branch, String(branch));
  }
});

test('Palette placement leaves all nodes clear without rearranging existing coordinates', () => {
  const nodes = [];
  for (let i = 0; i < MAX_NODES; i++) {
    const position = freePosition(nodes, { x: 12, y: -17 });
    assert.ok(position);
    for (const n of nodes) {
      assert.ok(Math.abs(n.position.x - position.x) >= NODE_WIDTH + 12 ||
        Math.abs(n.position.y - position.y) >= NODE_HEIGHT + 20, 'Overlapping node ' + i);
    }
    nodes.push(makeNode('delay', position));
  }
  assert.deepEqual(nodes[0].position, { x: 12, y: -17 });
  assert.deepEqual(freePosition(nodes, { x: 6500, y: 3900 }), { x: 6500, y: 3900 });
});
