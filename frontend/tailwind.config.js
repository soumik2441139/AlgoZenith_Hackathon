/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        canvas: '#090C11',
        surface: '#0F141C',
        elevated: '#151B26',
        border: '#222B3B',
        'border-strong': '#303C52',
        ink: '#E6ECF5',
        'ink-muted': '#8E9BB0',
        'ink-subtle': '#606D82',
        ai: '#8B5CF6',
        engine: '#06B6D4',
        pass: '#10B981',
        fail: '#F43F5E',
        warn: '#F59E0B',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        mono: ['"JetBrains Mono"', '"Cascadia Code"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
    },
  },
  plugins: [],
};
