import '@testing-library/jest-dom/vitest';
import { vi, afterEach } from 'vitest';
import { cleanup } from '@testing-library/react';

// Automatically cleanup DOM after each test
afterEach(() => {
  cleanup();
});

// jsdom does not implement Element.prototype.scrollIntoView
window.HTMLElement.prototype.scrollIntoView = vi.fn();
