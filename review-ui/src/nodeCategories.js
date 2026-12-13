export const NODE_TYPE_CATEGORIES = [
  ['Planning', 'square', ['Project', 'Goal', 'Task']],
  ['Architecture', 'triangle', ['ADR', 'DomainConcept', 'Service', 'Constraint', 'Risk']],
  ['Code and infrastructure', 'circle', ['Repository', 'Module', 'Class', 'Function', 'SourceFile', 'ApiEndpoint', 'DatabaseCollection', 'TestSuite', 'RuntimeComponent']],
  ['Execution', 'hexagon', ['Execution', 'Agent', 'Artifact', 'TestRun', 'Deployment']],
  ['Context', 'diamond', ['Observation', 'ConversationSummary']],
];
export const CATEGORIZED_TYPES = new Set(NODE_TYPE_CATEGORIES.flatMap(([, , members]) => members));

const shapeByType = new Map(NODE_TYPE_CATEGORIES.flatMap(([, shape, members]) =>
  members.map((type) => [type, shape])
));

export function nodeShape(type) {
  return shapeByType.get(type) ?? 'hexagon';
}


export function nodeTypeLabel(type, role) {
  if (type === 'Repository') {
    if (role === 'source') return 'Source repository';
    if (role === 'persistence') return 'Persistence adapter';
  }
  return {
    Service: 'Application service',
    RuntimeComponent: 'Runtime component',
    TestRun: 'Test run',
    TestSuite: 'Test suite',
  }[type] ?? type;
}
