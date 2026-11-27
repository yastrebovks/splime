const paths = {
  sidebarCollapse: "M3 3h18v18H3zM9 3v18M16 9l-3 3 3 3",
  sidebarExpand: "M3 3h18v18H3zM9 3v18M13 9l3 3-3 3",
  grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  library: "M5 4h11a3 3 0 0 1 3 3v13H7a2 2 0 0 1-2-2zM7 4v14",
  adapter: "M8 3v5M16 3v5M6 8h12v3a6 6 0 0 1-6 6v4M9 21h6",
  machine: "M4 5h16v10H4zM8 19h8M10 15v4M14 15v4",
  key: "M14 8a4 4 0 1 0-3.5 4l-4.5 4.5V19h2.5l.5-.5V16h2.5l2-2A4 4 0 0 0 14 8z",
  org: "M8 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM16 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM2 20a6 6 0 0 1 12 0M12 20a5 5 0 0 1 10 0",
  pulse: "M3 12h4l2-6 4 12 2-6h6",
  token: "M12 3 4 7v6c0 5 4 8 8 8s8-3 8-8V7zM9 12h6",
  settings: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4 12H2M22 12h-2M12 4V2M12 22v-2",
  google: "M21.4 12.2c0-.7-.1-1.3-.2-1.9H12v3.6h5.3a4.5 4.5 0 0 1-2 3 5.9 5.9 0 0 1-8.8-3.1 5.8 5.8 0 0 1 0-3.6 5.9 5.9 0 0 1 8.8-3.1l2.7-2.7A9.9 9.9 0 0 0 2.3 7.5a10 10 0 0 0 0 9 10 10 0 0 0 9.7 5.5c2.7 0 5-0.9 6.7-2.5 1.8-1.7 2.7-4.2 2.7-7.3z",
  login: "M10 17l5-5-5-5M15 12H3M21 3v18",
  sync: "M21 12a9 9 0 0 1-15.5 6.2L3 16M3 21v-5h5M3 12A9 9 0 0 1 18.5 5.8L21 8M21 3v5h-5",
  logout: "M14 17l5-5-5-5M19 12H8M5 3v18",
  plus: "M12 5v14M5 12h14",
  play: "M8 5v14l11-7z",
  copy: "M8 8h11v11H8zM5 16H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h11a1 1 0 0 1 1 1v1",
  download: "M12 3v12M7 10l5 5 5-5M5 21h14",
  close: "M6 6l12 12M18 6 6 18",
  chevron: "M6 9l6 6 6-6",
  theme: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 3v18",
  zoomIn: "M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM20 20l-4.5-4.5M11 8v6M8 11h6",
  zoomOut: "M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM20 20l-4.5-4.5M8 11h6",
  target: "M12 3v3M12 18v3M3 12h3M18 12h3M7.8 7.8a6 6 0 1 0 8.4 8.4 6 6 0 0 0-8.4-8.4zM10 12a2 2 0 1 0 4 0 2 2 0 0 0-4 0z",
  resetView: "M4 5v5h5M20 19v-5h-5M5.5 9A7 7 0 0 1 17 6.5M18.5 15A7 7 0 0 1 7 17.5",
  fullscreen: "M8 3H3v5M3 3l6 6M16 3h5v5M21 3l-6 6M8 21H3v-5M3 21l6-6M16 21h5v-5M21 21l-6-6",
  fullscreenExit: "M9 3v6H3M3 9l6-6M15 3v6h6M21 9l-6-6M9 21v-6H3M3 15l6 6M15 21v-6h6M21 15l-6 6",
};

export function icon(name) {
  return `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name] || paths.grid}" /></svg>`;
}
