# SoundWave Frontend

React + TypeScript + Material-UI frontend for SoundWave audio archiving platform.

## 🎨 Features

- **Pixel-perfect Login Page** - Matches the design specification exactly
- **Dark Theme** - Deep blue/purple color scheme
- **Material Design** - Using Material-UI components and icons
- **Responsive Audio Player** - Full playback controls
- **Modern Architecture** - React 18 + TypeScript + Vite

## 🚀 Development

### Install Dependencies

Requires Node.js `^22.13.0 || ^24.0.0 || >=26.0.0`. The file `.node-version` is the exact version CI and the Docker image use.

```bash
npm ci
```

### Run Development Server

Start Django first using the [standalone setup](../README.md#standalone-development-with-django-and-vite). In a second terminal, run the following from `frontend/`.

```bash
npm run dev
```

Open `http://127.0.0.1:3000` and sign in with the account you created.

### Build for Production

```bash
npm run build
```

The build output will be in the `dist/` directory.

## 📁 Project Structure

```
src/
├── api/           # API client and endpoints
├── components/    # Reusable components
│   ├── Sidebar.tsx
│   ├── TopBar.tsx
│   └── Player.tsx
├── pages/         # Page components
│   ├── LoginPage.tsx   # Pixel-perfect login page
│   ├── HomePage.tsx
│   ├── LibraryPage.tsx
│   ├── SearchPage.tsx
│   ├── FavoritesPage.tsx
│   └── SettingsPage.tsx
├── theme/         # Material-UI theme
├── types/         # TypeScript definitions
├── App.tsx        # Main app component
└── main.tsx       # Entry point
```

## 🎨 Design System

### Colors

- **Primary**: `#5C6BC0` (Indigo)
- **Secondary**: `#7E57C2` (Deep Purple)
- **Accent**: `#4ECDC4` (Cyan - for login page)
- **Background**: `#0A0E27` (Very Dark Blue)
- **Paper**: `#151932` (Dark Blue-Gray)

### Login Page Colors

- **Left Side**: `#A8DADC` (Light Cyan)
- **Right Side**: `#F1F3F4` (Light Gray)
- **Logo**: Dark Navy `#1D3557` + Cyan `#4ECDC4`
- **Button**: `#2D3748` (Dark Gray)

## 🔌 API Integration

Vite forwards `/api` and `/media` to `http://127.0.0.1:8000` by default. To use the [source Compose service](../README.md#build-from-source-with-docker-compose) instead, start Vite with `SW_PROXY_TARGET=http://127.0.0.1:8889 npm run dev`. The built app uses the same origin as the page.

## 📱 Responsive Design

The interface adapts to phone, tablet and desktop browsers, and can be installed as an app
(PWA) on each. This is about the browser only: the server image runs on Linux AMD64, as the
[main README](../README.md#prerequisites) explains.

## 🛠️ Technologies

- **React 18** - UI library
- **TypeScript** - Type safety
- **Material-UI (MUI)** - Component library
- **Vite** - Build tool
- **React Router** - Navigation
- **Axios** - HTTP client

## 🔐 Authentication

Django sets an HttpOnly session cookie after login. It expires after seven days by default. Your browser or password manager controls whether to save your password.

The initial Compose account must change its password before continuing.
After a successful password change, the browser that made the change stays signed in, including after a reload. Other browser sessions for that account require a new login on their next request.

## 🎵 Audio Player

The built-in audio player features:
- Play/Pause controls
- Progress bar with seek
- Volume control
- Previous/Next track
- Shuffle and Repeat
- Now playing information

Enjoy building with SoundWave! 🎧
