import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BaseEdge, Controls, Handle, Position, ReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { DetailLink } from './Details.jsx';
import { TASK_FILTER_STATES, visibleTaskState } from './taskStates.js';
import { blockerImpact, forwardConnectorPath, indexTaskBlockers, layoutTaskDependencies } from './taskBlockerMap.js';

const LABELS = {
  blocker: 'Focus task',
  immediate: 'Unblocks immediately',
  stillBlocked: 'Still blocked',
  downstream: 'Downstream',
};
const EDGE_COLOR = '#587783';
const SELECTED_EDGE_COLOR = '#00776e';
const CARD_WIDTH = 226;
const CARD_HEIGHT = 62;
const COLUMN_STEP = 302;
const ROW_STEP = 86;
const IMPACT_GROUPS = ['immediate', 'downstream', 'stillBlocked'];

function BlockerNode({ data }) {
  return <>
    {data.incoming.map((id, i) => <Handle key={id} id={id} type="target" position={Position.Left}
      style={{ top: handleOffset(i, data.incoming.length) }} className="blocker-handle" />)}
    <button type="button" className="blocker-node nodrag nopan" aria-pressed={data.inspecting}
      data-impact={data.group} onClick={() => data.inspect(data.task.key)}
      title={data.task.name}>
      <span className="blocker-node-name">{data.task.name}</span>
      <span className="blocker-node-impact">{LABELS[data.group] ?? data.state}</span>
    </button>
    {data.outgoing.map((id, i) => <Handle key={id} id={id} type="source" position={Position.Right}
      style={{ top: handleOffset(i, data.outgoing.length) }} className="blocker-handle" />)}
  </>;
}

function handleOffset(index, count) {
  return count === 1 ? '50%' : `${24 + 52 * index / (count - 1)}%`;
}

function ForwardConnector({ id, sourceX, sourceY, targetX, targetY, selected, data }) {
  const marker = `task-map-arrow-${useId()}`;
  const path = forwardConnectorPath(sourceX, sourceY, targetX, targetY, data.laneY);
  const color = selected ? SELECTED_EDGE_COLOR : EDGE_COLOR;
  const width = selected ? 3.5 : 1.5;
  return <>
    <defs>
      <marker id={marker} viewBox="0 0 10 10" refX="10" refY="5"
        markerWidth={selected ? 12 : 9} markerHeight={selected ? 12 : 9} markerUnits="userSpaceOnUse"
        orient="auto">
        <path d="M 0 0 L 10 5 L 0 10 Z" fill={color} />
      </marker>
    </defs>
    <BaseEdge id={id} path={path} markerEnd={`url(#${marker})`} interactionWidth={0}
      style={{ stroke: color, strokeWidth: width }} />
    <path d={path} className="blocker-edge-hit nopan" tabIndex={0} role="button"
      aria-label={data.label} aria-pressed={selected}
      onClick={() => data.select(id)}
      onKeyDown={(event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        data.select(id);
      }} />
  </>;
}

const NODE_TYPES = { blocker: BlockerNode };
const EDGE_TYPES = { forward: ForwardConnector };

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
  const [selectedEdge, setSelectedEdge] = useState(null);
  const index = useMemo(() => indexTaskBlockers(tasks, blockers), [tasks, blockers]);
  const layout = useMemo(() => layoutTaskDependencies(index), [index]);
  const choices = [...index.prerequisites.keys()];
  if (!choices.length) return <p className="blocker-empty">No open or in-progress tasks in this project.</p>;

  const blocker = index.prerequisites.has(focus) ? focus : choices[0];
  const impact = blockerImpact(index, blocker);
  const inspected = index.prerequisites.has(inspection) ? inspection : blocker;
  const detailsImpact = inspected === blocker ? impact : blockerImpact(index, inspected);
  const groups = new Map(IMPACT_GROUPS.flatMap((group) => impact[group].map((key) => [key, group])));
  const shortcuts = layout.forward.filter(({ source, target }) =>
    layout.columns.get(target) - layout.columns.get(source) > 1);
  const lanes = new Map(shortcuts.map((edge, i) => [edge, -20 - i * Math.min(14, 72 / shortcuts.length)]));
  const anchors = new Map(choices.map((key) => [key, { incoming: [], outgoing: [] }]));
  const edges = layout.forward.map((edge) => {
    const { source, target } = edge;
    const id = JSON.stringify([source, target]);
    anchors.get(source).outgoing.push(id);
    anchors.get(target).incoming.push(id);
    return {
      id, source, target, type: 'forward', sourceHandle: id, targetHandle: id,
      selected: id === selectedEdge, zIndex: id === selectedEdge ? 1 : 0,
      data: {
        laneY: lanes.get(edge),
        label: `${index.tasksByKey.get(source).name} blocks ${index.tasksByKey.get(target).name}`,
        select: (key) => setSelectedEdge((current) => current === key ? null : key),
      },
    };
  });
  const rows = new Map();
  const nodes = [...layout.columns].map(([key, column]) => {
    const row = rows.get(column) ?? 0;
    rows.set(column, row + 1);
    const task = index.tasksByKey.get(key);
    const { remaining, unavailable } = index.prerequisites.get(key);
    return {
      id: key, type: 'blocker', width: CARD_WIDTH, height: CARD_HEIGHT,
      position: { x: column * COLUMN_STEP, y: row * ROW_STEP },
      data: {
        task, ...anchors.get(key), group: key === blocker ? 'blocker' : groups.get(key),
        state: TASK_FILTER_STATES[visibleTaskState(task.status, remaining.length || unavailable)],
        inspecting: key === inspected, inspect: setInspection,
      },
    };
  });
  const fitOnOpen = Math.max(...rows.values()) <= 6 && rows.size <= 5;
  const selected = edges.find((edge) => edge.selected);
  return <div className="task-blocker-map">
    <div className="blocker-map-toolbar">
      <label>Focus task<select value={blocker} onChange={(event) => {
        setFocus(event.target.value);
        setInspection(null);
      }}>
        {choices.map((key) => <option key={key} value={key}>{index.tasksByKey.get(key).name}</option>)}
      </select></label>
      <dl className="blocker-map-counts" aria-live="polite">
        {IMPACT_GROUPS.map((group) => <div key={group}>
          <dt>{LABELS[group]}</dt><dd>{impact[group].length}</dd>
        </div>)}
      </dl>
    </div>
    <p className="muted blocker-map-legend" aria-live="polite">
      {selected ? selected.data.label : 'Select an arrow to highlight the dependency from blocker to waiting task.'}
    </p>
    {layout.circular.length > 0 && <p className="muted blocker-map-legend">
      Circular prerequisites are shown in Task details.
    </p>}
    <div className="blocker-map-layout">
      <div className="blocker-map-canvas" role="region" aria-label="Task blocker graph">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES}
          nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
          nodesFocusable={false} edgesFocusable={false} fitView={fitOnOpen}
          defaultViewport={{ x: 20, y: shortcuts.length ? 100 : 20, zoom: 0.9 }} fitViewOptions={{ maxZoom: 1, padding: 0.2 }}
          minZoom={0.05} maxZoom={1.5} panOnScroll zoomOnScroll={false}
          onPaneClick={() => setSelectedEdge(null)} proOptions={{ hideAttribution: true }}>
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <BlockerDetails task={index.tasksByKey.get(inspected)} index={index} impact={detailsImpact}
        projectKey={projectKey} navigate={navigate} />
    </div>
  </div>;
}
