import type { Analysis, Catalog } from './types';

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error('Could not reach the backend. Check that it is running and retry.');
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) {
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'The backend did not return a usable response.');
  }
  return body as T;
}

export const getCatalog = () => request<Catalog>('/api/v1/catalog');

export function ask(question: string, history: { question: string; answer: string }[]) {
  return request<Analysis>('/api/v1/questions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, history }),
  });
}
