import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BaseEdge, Controls, Handle, Position, ReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { DetailLink } from './Details.jsx';
import { TASK_FILTER_STATES, visibleTaskState } from './taskStates.js';
import { assignConnectorLanes, dependencyHighlight, forwardConnectorPath, indexTaskBlockers,
  layoutTaskDependencies } from './taskBlockerMap.js';

const EDGE_COLOR = '#587783';
const SELECTED_EDGE_COLOR = '#00776e';
const UPSTREAM_EDGE_COLOR = '#a96e00';
const DOWNSTREAM_EDGE_COLOR = '#267fa8';
const CHAIN_LABEL = {
  upstream: 'Upstream blocker',
  downstream: 'Downstream task',
  both: 'Upstream blocker and downstream task',
};
const CARD_WIDTH = 226;
const CARD_HEIGHT = 62;
const ROW_STEP = 86;

function BlockerNode({ data }) {
  return <>
    {data.incoming.map((id, i) => <Handle key={id} id={id} type="target" position={Position.Left}
      style={{ top: handleOffset(i, data.incoming.length) }} className="blocker-handle" />)}
    <button type="button" className="blocker-node nodrag nopan" aria-pressed={data.inspecting}
      data-chain={data.chain} aria-description={CHAIN_LABEL[data.chain]}
      data-endpoint={data.endpoint || undefined} onClick={() => data.inspect(data.task.key)}
      title={data.task.name}>
      <span className="blocker-node-name">{data.task.name}</span>
      <span className="blocker-node-impact">{data.state}</span>
    </button>
    {data.hasOutgoing && <Handle type="source" position={Position.Right} className="blocker-handle" />}
  </>;
}

function handleOffset(index, count) {
  return count === 1 ? '50%' : `${24 + 52 * index / (count - 1)}%`;
}

function ForwardConnector({ id, sourceX, sourceY, targetX, targetY, selected, data }) {
  const marker = `task-map-arrow-${useId()}`;
  const path = forwardConnectorPath(sourceX, sourceY, targetX, targetY, data.route);
  const { chain } = data;
  const emphasized = selected || Boolean(chain);
  let color = EDGE_COLOR;
  if (selected) color = SELECTED_EDGE_COLOR;
  else if (chain === 'upstream') color = UPSTREAM_EDGE_COLOR;
  else if (chain) color = DOWNSTREAM_EDGE_COLOR;
  const width = emphasized ? 3.5 : 1.5;
  return <>
    <defs>
      <marker id={marker} viewBox="0 0 10 10" refX="10" refY="5"
        markerWidth={emphasized ? 12 : 9} markerHeight={emphasized ? 12 : 9} markerUnits="userSpaceOnUse"
        orient="auto">
        <path d="M 0 0 L 10 5 L 0 10 Z" fill={color} />
      </marker>
    </defs>
    <BaseEdge id={id} path={path} markerEnd={`url(#${marker})`} interactionWidth={0}
      style={{ stroke: color, strokeWidth: width }} />
    {chain === 'both' && <path d={path} fill="none" stroke={UPSTREAM_EDGE_COLOR}
      strokeWidth={width} strokeDasharray="6 5" pointerEvents="none" />}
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

function taskState(index, task) {
  const prerequisites = index.prerequisites.get(task.key);
  return TASK_FILTER_STATES[visibleTaskState(task.status, prerequisites?.remaining.length || prerequisites?.unavailable)];
}

function TaskSummary({ task, index }) {
  return <dl>
    <div><dt>State</dt><dd>{taskState(index, task)}</dd></div>
    {task.owner && <div><dt>Owner</dt><dd>{task.owner}</dd></div>}
    {task.priority && <div><dt>Priority</dt><dd>{task.priority}</dd></div>}
  </dl>;
}

function BlockerDetails({ taskKey, edge, highlight, index, projectKey, navigate }) {
  const panelRef = useRef(null);
  const { tasksByKey, prerequisites } = index;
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

  function endpoint(label, key) {
    return <section>
      <h4>{label}</h4>
      {taskLink(key)}
      <TaskSummary task={tasksByKey.get(key)} index={index} />
    </section>;
  }

  let taskDetails;
  if (taskKey) {
    const task = tasksByKey.get(taskKey);
    const { remaining, unavailable } = prerequisites.get(taskKey);
    const { upstream, impact: { immediate, stillBlocked, downstream } } = highlight;
    const affected = [
      ...immediate.map((key) => [key, 'Only remaining blocker']),
      ...stillBlocked.map((key) => [key, 'Has other prerequisites']),
      ...downstream.map((key) => [key, 'Indirect dependency']),
    ];
    taskDetails = <>
      <h4>{taskLink(taskKey)}</h4>
      <TaskSummary task={task} index={index} />
      <h4 className="blocker-chain-heading" data-chain="upstream">Upstream blockers</h4>
      {upstream.length > 0 && <ul>{upstream.map((key) => <li key={key}>
        {taskLink(key)}{!remaining.includes(key) && <small>Indirect dependency</small>}
      </li>)}</ul>}
      {unavailable && <p>Some direct prerequisites are unavailable.</p>}
      {!upstream.length && !unavailable && <p>None</p>}
      <h4 className="blocker-chain-heading" data-chain="downstream">Downstream tasks</h4>
      {affected.length ? <ul>{affected.map(([key, note]) => <li key={key}>
        {taskLink(key)}<small>{note}</small>
      </li>)}</ul> : <p>None</p>}
    </>;
  }

  return <details className="blocker-details" ref={panelRef}>
    <summary>{edge ? 'Dependency details' : 'Task details'}</summary>
    <div aria-live="polite">
      {edge ? <>
        {endpoint('Source · Blocker', edge.source)}
        {endpoint('Destination · Blocked task', edge.target)}
      </> : taskDetails ?? <p>Select a task or arrow to see its dependencies.</p>}
    </div>
  </details>;
}

export default function TaskBlockerMap({ tasks, blockers, projectKey, navigate }) {
  const [selection, setSelection] = useState(null);
  const index = useMemo(() => indexTaskBlockers(tasks, blockers), [tasks, blockers]);
  const layout = useMemo(() => layoutTaskDependencies(index), [index]);
  const { columnX, routes, topY } = useMemo(() => assignConnectorLanes(layout, CARD_WIDTH), [layout]);
  if (!layout.columns.size) return <p className="blocker-empty">No open or in-progress tasks in this project.</p>;

  const taskKey = index.prerequisites.has(selection?.task) ? selection.task : null;
  const highlight = taskKey ? dependencyHighlight(index, taskKey) : null;
  const incoming = new Map([...layout.columns.keys()].map((key) => [key, []]));
  const edges = layout.forward.map(({ source, target }, i) => {
    const id = JSON.stringify([source, target]);
    incoming.get(target).push(id);
    const selected = selection?.edge === id;
    const chain = highlight?.arrowDirection(source, target);
    return {
      id, source, target, type: 'forward', targetHandle: id,
      selected, zIndex: selected || chain ? 1 : 0,
      data: {
        route: routes[i], chain,
        label: `${index.tasksByKey.get(source).name} blocks ${index.tasksByKey.get(target).name}`,
        select: (key) => setSelection((current) => current?.edge === key ? null : { edge: key }),
      },
    };
  });
  const selected = edges.find((edge) => edge.selected);
  const rows = new Map();
  const nodes = [...layout.columns].map(([key, column]) => {
    const row = rows.get(column) ?? 0;
    rows.set(column, row + 1);
    const task = index.tasksByKey.get(key);
    return {
      id: key, type: 'blocker', width: CARD_WIDTH, height: CARD_HEIGHT,
      position: { x: columnX[column], y: row * ROW_STEP },
      data: {
        task, incoming: incoming.get(key), hasOutgoing: index.dependents.has(key),
        state: taskState(index, task), endpoint: selected?.source === key || selected?.target === key,
        inspecting: key === taskKey, chain: highlight?.taskDirection(key),
        inspect: (key) => setSelection((current) => current?.task === key ? null : { task: key }),
      },
    };
  });
  const fitOnOpen = topY >= -36 && Math.max(...rows.values()) <= 6 && rows.size <= 5;
  return <div className="task-blocker-map">
    {layout.circular.length > 0 && <p className="muted blocker-map-legend">
      Circular prerequisites are shown in Task details.
    </p>}
    <div className="blocker-map-layout">
      <div className="blocker-map-canvas" role="region" aria-label="Task blocker graph">
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES}
          nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
          nodesFocusable={false} edgesFocusable={false} fitView={fitOnOpen}
          defaultViewport={{ x: 20, y: 20 - topY * 0.9, zoom: 0.9 }} fitViewOptions={{ maxZoom: 1, padding: 0.2 }}
          minZoom={0.05} maxZoom={1.5} panOnScroll zoomOnScroll={false}
          onPaneClick={() => setSelection(null)} proOptions={{ hideAttribution: true }}>
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <BlockerDetails taskKey={taskKey} edge={selected} highlight={highlight} index={index}
        projectKey={projectKey} navigate={navigate} />
    </div>
  </div>;
}
