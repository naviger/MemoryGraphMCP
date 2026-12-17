import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Controls, Handle, MarkerType, Position, ReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { DetailLink } from './Details.jsx';
import { TASK_FILTER_STATES, visibleTaskState } from './taskStates.js';
import { blockerImpact, indexTaskBlockers } from './taskBlockerMap.js';

const LABELS = {
  blocker: 'Selected blocker',
  immediate: 'Unblocks immediately',
  stillBlocked: 'Still blocked',
  downstream: 'Downstream',
};
const EDGE_COLOR = '#587783';
const IMPACT_GROUPS = ['immediate', 'downstream', 'stillBlocked'];

function BlockerNode({ data }) {
  return <>
    <Handle type="target" position={Position.Left} className="blocker-handle" />
    <button type="button" className="blocker-node nodrag nopan" aria-pressed={data.inspecting}
      data-impact={data.group} onClick={() => data.inspect(data.task.key)}
      title={data.task.name}>
      <span className="blocker-node-name">{data.task.name}</span>
      <span className="blocker-node-impact">{LABELS[data.group]}</span>
    </button>
    <Handle type="source" position={Position.Right} className="blocker-handle" />
  </>;
}

const NODE_TYPES = { blocker: BlockerNode };

function BlockerDetails({ task, index, impact, projectKey, navigate }) {
  const panelRef = useRef(null);
  const { tasksByKey, prerequisites } = index;
  const { remaining, unavailable } = prerequisites.get(task.key);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    const layout = panel.parentElement;
    let previous;
    function syncPlacement() {
      const beside = getComputedStyle(panel).getPropertyValue('--blocker-details-beside').trim() === '1';
      if (beside !== previous) {
        panel.open = beside;
        previous = beside;
      }
    }
    syncPlacement();
    const observer = new ResizeObserver(syncPlacement);
    observer.observe(layout);
    return () => observer.disconnect();
  }, []);

  function taskLink(key) {
    return <DetailLink destination="entities" entityKey={key} navigate={navigate} scope={{ projectKey }}>
      {tasksByKey.get(key).name}
    </DetailLink>;
  }

  return <details className="blocker-details" ref={panelRef}>
    <summary>Task details</summary>
    <h4>{taskLink(task.key)}</h4>
    <dl>
      <div><dt>State</dt><dd>{TASK_FILTER_STATES[visibleTaskState(task.status, remaining.length || unavailable)]}</dd></div>
      {task.owner && <div><dt>Owner</dt><dd>{task.owner}</dd></div>}
      {task.priority && <div><dt>Priority</dt><dd>{task.priority}</dd></div>}
    </dl>
    <h4>Remaining prerequisites</h4>
    {remaining.length > 0 && <ul>{remaining.map((key) => <li key={key}>{taskLink(key)}</li>)}</ul>}
    {unavailable && <p>Some prerequisites are unavailable.</p>}
    {!remaining.length && !unavailable && <p>None</p>}
    {IMPACT_GROUPS.map((group) => impact[group].length > 0 && <div key={group}>
      <h4>{LABELS[group]} <span className="muted">({impact[group].length})</span></h4>
      <ul>{impact[group].map((key) => <li key={key}>{taskLink(key)}</li>)}</ul>
    </div>)}
  </details>;
}

export default function TaskBlockerMap({ tasks, blockers, projectKey, navigate }) {
  const [focus, setFocus] = useState(null);
  const [inspection, setInspection] = useState(null);
  const index = useMemo(() => indexTaskBlockers(tasks, blockers), [tasks, blockers]);
  const choices = useMemo(() => [...index.dependents.keys()].map((key) => {
    const { immediate, downstream, stillBlocked } = blockerImpact(index, key);
    return { key, immediate: immediate.length, affected: immediate.length + downstream.length + stillBlocked.length };
  }).sort((left, right) => right.immediate - left.immediate || right.affected - left.affected
    || index.tasksByKey.get(left.key).name.localeCompare(index.tasksByKey.get(right.key).name)
    || left.key.localeCompare(right.key)), [index]);
  if (!choices.length) return <p className="blocker-empty">No active tasks block other active tasks in this project.</p>;

  const blocker = choices.some(({ key }) => key === focus) ? focus : choices[0].key;
  const impact = blockerImpact(index, blocker);
  const inspected = impact.distance.has(inspection) ? inspection : blocker;
  const detailsImpact = inspected === blocker ? impact : blockerImpact(index, inspected);
  const groups = new Map(IMPACT_GROUPS.flatMap((group) => impact[group].map((key) => [key, group])));
  const columns = new Map();
  for (const [key, distance] of impact.distance) {
    if (!columns.has(distance)) columns.set(distance, []);
    columns.get(distance).push(key);
  }
  const nodes = [...columns].flatMap(([column, keys]) => keys.map((key, row) => ({
    id: key,
    type: 'blocker',
    width: 226,
    height: 62,
    position: { x: column * 278, y: (row - (keys.length - 1) / 2) * 94 },
    data: { task: index.tasksByKey.get(key), group: groups.get(key) ?? 'blocker',
      inspecting: key === inspected, inspect: setInspection },
  })));
  const edges = impact.edges.map(({ source, target }) => ({
    id: JSON.stringify([source, target]), source, target, type: 'smoothstep',
    ariaLabel: `${index.tasksByKey.get(source).name} blocks ${index.tasksByKey.get(target).name}`,
    markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16, color: EDGE_COLOR },
    style: { stroke: EDGE_COLOR, strokeWidth: 1.5 },
  }));

  return <div className="task-blocker-map">
    <div className="blocker-map-toolbar">
      <label>Blocker<select value={blocker} onChange={(event) => {
        setFocus(event.target.value);
        setInspection(null);
      }}>
        {choices.map(({ key }) => <option key={key} value={key}>{index.tasksByKey.get(key).name}</option>)}
      </select></label>
      <dl className="blocker-map-counts" aria-live="polite">
        {IMPACT_GROUPS.map((group) => <div key={group}>
          <dt>{LABELS[group]}</dt><dd>{impact[group].length}</dd>
        </div>)}
      </dl>
    </div>
    <p className="muted blocker-map-legend">Arrows point from a blocker to the task waiting on it. Downstream tasks may have other prerequisites.</p>
    <div className="blocker-map-layout">
      <div className="blocker-map-canvas" role="region" aria-label="Task blocker graph">
        <ReactFlow key={blocker} nodes={nodes} edges={edges} nodeTypes={NODE_TYPES}
          nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
          nodesFocusable={false} edgesFocusable={false} fitView fitViewOptions={{ maxZoom: 1, padding: 0.2 }}
          minZoom={0.05} maxZoom={1.5} panOnScroll={false} zoomOnScroll={false}
          proOptions={{ hideAttribution: true }}>
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <BlockerDetails task={index.tasksByKey.get(inspected)} index={index} impact={detailsImpact}
        projectKey={projectKey} navigate={navigate} />
    </div>
  </div>;
}
