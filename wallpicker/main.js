const remoteMain = require('@electron/remote/main')
remoteMain.initialize()

const fs = require('fs')
const path = require('path')

const electronLocalshortcut = require('electron-localshortcut')
const windowStateKeeper = require('electron-window-state')

const utils = require('./js/utils')

// Modules to control application life and create native browser window
const { app, BrowserWindow, clipboard, dialog, ipcMain } = require('electron')

// Keep a global reference of the window object, if you don't, the window will
// be closed automatically when the JavaScript object is garbage collected.
let mainWindow

let minWindowWidth = 800
let minWindowHeight = 600

// How often the window size is corrected at most. One correction is
// enough for a fixed offset; the further attempts are there for an offset
// that needs a second pass.
const settleAttempts = 4

// Make the window report the size that was saved.
//
// The size handed to a BrowserWindow and the size getBounds() reports
// differ by an offset that depends on the environment: the invisible
// resize border of a window is a fixed number of physical pixels, so its
// size in pixels depends on the scale factor of the display, and a remote
// session does not always have that border at all. A fixed correction is
// therefore only right for the one environment it was measured in - the
// window grows or shrinks by the difference on every start.
//
// So the window is measured once it exists and corrected until getBounds()
// reports the saved size. The next start then restores the same size
// again, whatever the offset of this environment is.
function settleWindowSize (win, width, height) {
  let applyWidth = width
  let applyHeight = height

  for (let attempt = 0; attempt < settleAttempts; ++attempt) {
    const bounds = win.getBounds()
    const deltaWidth = width - bounds.width
    const deltaHeight = height - bounds.height
    if (deltaWidth == 0 && deltaHeight == 0) {
      return
    }

    // The offset is the same for every attempt, so adding the measured
    // error to what is applied converges on the saved size.
    applyWidth = Math.max(applyWidth + deltaWidth, minWindowWidth)
    applyHeight = Math.max(applyHeight + deltaHeight, minWindowHeight)
    win.setBounds({
      x: bounds.x,
      y: bounds.y,
      width: applyWidth,
      height: applyHeight
    })
  }
}

function createWindow () {
  // Load the previous state with fallback to defaults
  let mainWindowState = windowStateKeeper({
    defaultWidth: minWindowWidth,
    defaultHeight: minWindowHeight
  })

  // Create the browser window.
  mainWindow = new BrowserWindow({
    x: mainWindowState.x,
    y: mainWindowState.y,
    width: mainWindowState.width,
    height: mainWindowState.height,
    minWidth: minWindowWidth,
    minHeight: minWindowHeight,
    webPreferences: {
      nodeIntegration: true,
      nodeIntegrationInWorker: true,
      contextIsolation: false,
      enableRemoteModule: true
    }
  })

  remoteMain.enable(mainWindow.webContents)

  // A maximized or full screen window has no size of its own to restore,
  // so it is left alone.
  if (mainWindowState.isMaximized) {
    mainWindow.maximize()
  } else if (mainWindowState.isFullScreen) {
    mainWindow.setFullScreen(true)
  } else {
    settleWindowSize(mainWindow, mainWindowState.width, mainWindowState.height)
  }

  mainWindow.setMenu(null)

  // and load the index.html of the app.
  mainWindow.loadFile('index.html')

  if (!fs.existsSync(path.join(__dirname, 'assets/RELEASED'))) {
    // Open the DevTools.
    mainWindow.webContents.openDevTools()
  }

  // Emitted when the window is closed.
  mainWindow.on('closed', function () {
    // Dereference the window object, usually you would store windows
    // in an array if your app supports multi windows, this is the time
    // when you should delete the corresponding element.
    mainWindow = null
  })

  // Send Message
  mainWindow.webContents.on('did-finish-load', () => {
    mainWindow.webContents.send('set-userData-path', app.getPath('userData'))
  })

  let accelerator = 'Ctrl+F'
  if (utils.isMacOS()) {
    accelerator = 'Command+F'
  }
  electronLocalshortcut.register(mainWindow, accelerator, () => {
    mainWindow.webContents.send('on-find')
  })

  // Let us register listeners on the window, so we can update the state
  // automatically (the listeners will be removed when the window is closed)
  // and restore the maximized or full screen state
  mainWindowState.manage(mainWindow)
}

// This method will be called when Electron has finished
// initialization and is ready to create browser windows.
// Some APIs can only be used after this event occurs.
app.on('ready', createWindow)

// Quit when all windows are closed.
app.on('window-all-closed', function () {
  // On macOS it is common for applications and their menu bar
  // to stay active until the user quits explicitly with Cmd + Q
  app.quit()
})

app.on('activate', function () {
  // On macOS it's common to re-create a window in the app when the
  // dock icon is clicked and there are no other windows open.
  if (mainWindow === null) createWindow()
})

ipcMain.on('dialog', (event, arg) => {
  dialog.showMessageBox(
    mainWindow, {
    type: arg.type,
    buttons: ['OK'],
    title: arg.title,
    message: arg.message
  })
})

ipcMain.handle('clipboard-write-text', (event, text) => {
  clipboard.writeText(String(text ?? ''))
})

// In this file you can include the rest of your app's specific main process
// code. You can also put them in separate files and require them here.
