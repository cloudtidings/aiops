// Private stdin/stdout adapter for deploy-aiops-monitoring.py. Never log the definition.
import { readFileSync } from 'node:fs';
import { reflexDefinition } from '../apps/oncall/src/activator.ts';

const { target, groups, contacts, start, now, challenges } = JSON.parse(readFileSync(0, 'utf8'));
const entities = [];
for (const { name, query } of groups) {
  const monitor = {
    id: `aiops:${name}`, name, signal: 'error_rate', service: null, windowMinutes: 15, warn: null, alert: 1,
    message: `Inspect ${name} in the AIOps database. Check the source, service, signal and UTC window before responding.`,
    authored: { actions: { teams: { recipients: contacts.teams }, email: { to: contacts.email }, page: null } },
  };
  const exported = reflexDefinition(monitor, target, 'AIOps', { start, now, placeholderRecipient: '' });
  if (exported.rules.length !== 2 || exported.rules.some((rule) => rule.placeholder)) throw new Error('Missing contact point');
  for (const entity of exported.entities) {
    const { payload } = entity;
    if (entity.type === 'kqlSource-v1') payload.query.queryString = query;
    if (payload.definition?.type !== 'Rule') continue;
    payload.description = 'Managed by RTI AIOps monitoring';
    const instance = JSON.parse(payload.definition.instance);
    const detect = instance.steps.find((step) => step.name === 'EventDetectStep');
    // A transition shared across services would mask a second service failing in the same poll.
    detect.rows[0].arguments[0].value = 'Notify';
    detect.rows[1] = {
      name: 'NumberValueCondition', kind: 'NumberValueCondition',
      arguments: [{ name: 'op', type: 'string', value: 'IsGreaterThan' }, { name: 'threshold', type: 'number', value: 0 }],
    };
    const binding = instance.steps.find((step) => step.name === 'ActStep').rows[0];
    if (challenges) {
      const channel = binding.kind === 'TeamsMessage' ? 'teams' : 'email';
      binding.arguments.find((arg) => arg.name === 'optionalMessage').values[0].value =
        `TEST ONLY - no incident. Receipt: ${challenges[channel]}`;
    } else {
      binding.arguments.find((arg) => arg.name === 'additionalInformation').values =
        ['Timestamp', 'Source', 'Service', 'Signal', 'State', 'Value'].map((field) => ({
          kind: 'NameReferencePair', type: 'complex', arguments: [
            { name: 'name', type: 'string', value: field },
            { name: 'reference', kind: 'EventFieldReference', type: 'complexReference',
              arguments: [{ name: 'fieldName', type: 'string', value: field }] },
          ],
        }));
    }
    payload.definition.instance = JSON.stringify(instance);
  }
  entities.push(...exported.entities);
}
process.stdout.write(JSON.stringify(entities));
