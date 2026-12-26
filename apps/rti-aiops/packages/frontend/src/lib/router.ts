import { useSyncExternalStore } from 'react';

export type Route =
  | { name: 'overview' }
  | { name: 'telemetry' }
  | { name: 'dataAgent' }
  | { name: 'pages'; q: string }
  | { name: 'page'; id: number }
  | { name: 'teams' }
  | { name: 'teamSetup' }
  | { name: 'team'; id: string }
  | { name: 'schedules' }
  | { name: 'scheduleSetup'; id: string | null }
  | { name: 'schedule'; id: string }
  | { name: 'escalations' }
  | { name: 'policySetup'; id: string | null }
  | { name: 'escalation'; id: string }
  | { name: 'rules' }
  | { name: 'ruleRecommendations' }
  | { name: 'rule'; id: number }
  | { name: 'ruleNew'; from: number | null }
  | { name: 'ruleEdit'; id: number }
  | { name: 'analytics' }
  | { name: 'sreAgent'; id: string | null }
  | { name: 'settings' }
  | { name: 'onCallRecommendations' }
  | { name: 'notFound'; path: string };

export type Section = 'overview' | 'telemetry' | 'dataAgent' | 'pages' | 'teams' | 'schedules' | 'escalations' | 'rules' | 'analytics' | 'sreAgent' | 'settings';

export interface ParsedRoute {
  route: Route;
  /** Hash path without the query string. */
  path: string;
}

export function parseHash(hash: string): ParsedRoute {
  const raw = hash.replace(/^#/, '') || '/';
  const [pathPart, search = ''] = raw.split('?');
  const path = pathPart.startsWith('/') ? pathPart : `/${pathPart}`;
  const params = new URLSearchParams(search);
  const [area, id, sub] = path.split('/').filter(Boolean).map(decodeURIComponent);
  const numeric = id !== undefined && /^\d+$/.test(id) ? Number(id) : null;
  const route = ((): Route => {
    switch (area) {
      case undefined:
        return { name: 'overview' };
      case 'telemetry':
        return id === undefined ? { name: 'telemetry' } : { name: 'notFound', path };
      case 'data-agent':
        return id === undefined ? { name: 'dataAgent' } : { name: 'notFound', path };
      case 'pages':
        if (id === undefined) return { name: 'pages', q: params.get('q') ?? '' };
        return numeric !== null ? { name: 'page', id: numeric } : { name: 'notFound', path };
      case 'teams':
        if (id === 'setup' && sub === undefined) return { name: 'teamSetup' };
        return id ? { name: 'team', id } : { name: 'teams' };
      case 'schedules':
        if (id === 'setup' && sub === undefined) return { name: 'scheduleSetup', id: params.get('schedule') || null };
        return id ? { name: 'schedule', id } : { name: 'schedules' };
      case 'escalations':
        if (id === 'setup' && sub === undefined) return { name: 'policySetup', id: params.get('policy') || null };
        return id ? { name: 'escalation', id } : { name: 'escalations' };
      case 'rules': {
        if (id === undefined) return { name: 'rules' };
        if (id === 'recommend' && sub === undefined) return { name: 'ruleRecommendations' };
        if (id === 'new' && sub === undefined) {
          const from = params.get('from');
          return { name: 'ruleNew', from: from && /^\d+$/.test(from) ? Number(from) : null };
        }
        if (numeric === null) return { name: 'notFound', path };
        if (sub === undefined) return { name: 'rule', id: numeric };
        return sub === 'edit' ? { name: 'ruleEdit', id: numeric } : { name: 'notFound', path };
      }
      case 'analytics':
        return { name: 'analytics' };
      case 'sre-agent':
        if (id === undefined) return { name: 'sreAgent', id: null };
        return /^[0-9a-f]{32}$/.test(id) && sub === undefined ? { name: 'sreAgent', id } : { name: 'notFound', path };
      case 'settings':
        if (id === 'recommend' && sub === undefined) return { name: 'onCallRecommendations' };
        return { name: 'settings' };
      default:
        return { name: 'notFound', path };
    }
  })();
  return { route, path };
}

export function sectionOf(route: Route): Section | null {
  switch (route.name) {
    case 'overview':
    case 'telemetry':
    case 'dataAgent':
      return route.name;
    case 'pages':
    case 'page':
      return 'pages';
    case 'teams':
    case 'teamSetup':
    case 'team':
      return 'teams';
    case 'schedules':
    case 'scheduleSetup':
    case 'schedule':
      return 'schedules';
    case 'escalations':
    case 'policySetup':
    case 'escalation':
      return 'escalations';
    case 'rules':
    case 'ruleRecommendations':
    case 'rule':
    case 'ruleNew':
    case 'ruleEdit':
      return 'rules';
    case 'analytics':
      return 'analytics';
    case 'sreAgent':
      return 'sreAgent';
    case 'settings':
    case 'onCallRecommendations':
      return 'settings';
    case 'notFound':
      return null;
  }
}

function subscribe(listener: () => void) {
  window.addEventListener('hashchange', listener);
  return () => window.removeEventListener('hashchange', listener);
}

export function useHash(): string {
  return useSyncExternalStore(subscribe, () => window.location.hash, () => '');
}

export function navigate(path: string): void {
  window.location.hash = path;
}

export const paths = {
  overview: () => '/',
  telemetry: () => '/telemetry',
  dataAgent: () => '/data-agent',
  pages: (q = '') => `/pages${q ? `?q=${encodeURIComponent(q)}` : ''}`,
  page: (id: number) => `/pages/${id}`,
  teams: () => '/teams',
  teamSetup: () => '/teams/setup',
  team: (id: string) => `/teams/${encodeURIComponent(id)}`,
  schedules: () => '/schedules',
  scheduleSetup: (id?: string) => `/schedules/setup${id ? `?schedule=${encodeURIComponent(id)}` : ''}`,
  schedule: (id: string) => `/schedules/${encodeURIComponent(id)}`,
  escalations: () => '/escalations',
  policySetup: (id?: string) => `/escalations/setup${id ? `?policy=${encodeURIComponent(id)}` : ''}`,
  escalation: (id: string) => `/escalations/${encodeURIComponent(id)}`,
  rules: () => '/rules',
  ruleRecommendations: () => '/rules/recommend',
  rule: (id: number) => `/rules/${id}`,
  ruleNew: (from?: number) => `/rules/new${from ? `?from=${from}` : ''}`,
  ruleEdit: (id: number) => `/rules/${id}/edit`,
  analytics: () => '/analytics',
  sreAgent: (investigationId?: string) => (investigationId ? `/sre-agent/${investigationId}` : '/sre-agent'),
  settings: () => '/settings',
  onCallRecommendations: () => '/settings/recommend',
};

export const href = (path: string) => `#${path}`;

