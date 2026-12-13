#!/usr/bin/env python3
"""Build Standalone Offline HTML App + Native Signed Android APK (PianoScore Studio v3.0.0)."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

import app as studio_app
import exporters as ex

HERE = Path(__file__).resolve().parent
OUTPUT_DIR = HERE / 'output'
DIST_DIR = HERE / 'dist'
BUILD_DIR = HERE / '.apk_build'
SIGN_DIR = HERE / '.apk_signing'


def _find_android_sdk() -> Path:
    cands = []
    for env_k in ('ANDROID_SDK_ROOT', 'ANDROID_HOME'):
        v = os.environ.get(env_k, '').strip()
        if v:
            cands.append(Path(v).expanduser())
    home = Path.home()
    cands.extend([
        home / 'Android/Sdk',
        Path('/usr/lib/android-sdk'),
        Path('/opt/android-sdk'),
        HERE.parent / 'magic-tower/.android-build/sdk-cache',
    ])
    for c in cands:
        if (c / 'build-tools').is_dir() and (c / 'platforms').is_dir():
            return c
    return cands[0]


def _resolve_sdk_tools(sdk_root: Path) -> tuple[Path, Path]:
    bt_dirs = sorted((sdk_root / 'build-tools').glob('*'), reverse=True) if (sdk_root / 'build-tools').is_dir() else []
    plat_dirs = sorted((sdk_root / 'platforms').glob('android-*'), reverse=True) if (sdk_root / 'platforms').is_dir() else []
    bt = bt_dirs[0] if bt_dirs else (sdk_root / 'build-tools/35.0.0')
    jar = (plat_dirs[0] / 'android.jar') if plat_dirs else (sdk_root / 'platforms/android-35/android.jar')
    return bt, jar


SDK_ROOT = _find_android_sdk()
BUILD_TOOLS, ANDROID_JAR = _resolve_sdk_tools(SDK_ROOT)
AAPT2 = BUILD_TOOLS / 'aapt2'
D8 = BUILD_TOOLS / 'd8'
ZIPALIGN = BUILD_TOOLS / 'zipalign'
APKSIGNER = BUILD_TOOLS / 'apksigner'
AAPT = BUILD_TOOLS / 'aapt'


def find_javac() -> Path:
    java_home = os.environ.get('JAVA_HOME', '').strip()
    if java_home and (Path(java_home) / 'bin/javac').is_file():
        return Path(java_home) / 'bin/javac'
    which_jc = shutil.which('javac')
    if which_jc:
        return Path(which_jc)
    for sys_jc in sorted(Path('/usr/lib/jvm').glob('*/bin/javac'), reverse=True):
        if sys_jc.is_file():
            return sys_jc
    overlay_root = Path.home() / '.local/share/containers/storage/overlay'
    if overlay_root.is_dir():
        for ov_jc in sorted(overlay_root.glob('*/diff/usr/lib/jvm/*/bin/javac')):
            if ov_jc.is_file() and (ov_jc.parent.parent / 'conf/security/java.security').is_file():
                return ov_jc
    raise FileNotFoundError('Could not locate javac binary (install OpenJDK 17+ or set JAVA_HOME)')


def generate_app_icon(out_png: Path, size_px: int = 192) -> None:
    """Render a crisp Piano Keyboard + Golden Treble Clef launcher icon PNG."""
    with studio_app._EXPORT_LOCK:
        _generate_app_icon_locked(out_png, size_px)


def _generate_app_icon_locked(out_png: Path, size_px: int = 192) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    dpi = 100
    fig, ax = plt.subplots(figsize=(size_px / dpi, size_px / dpi), dpi=dpi)
    fig.patch.set_alpha(0.0)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis('off')

    bg = FancyBboxPatch((4, 4), 92, 92, boxstyle='round,pad=2,rounding_size=22',
                        facecolor='#0b1120', edgecolor='#06b6d4', lw=3.5)
    ax.add_patch(bg)

    # Piano keys at bottom half
    for i in range(5):
        wx = 14 + i * 14.5
        ax.add_patch(Rectangle((wx, 14), 13.0, 34.0, facecolor='#f8fafc', edgecolor='#334155', lw=1.0))
    for i in (0, 1, 3, 4):
        bx = 22.5 + i * 14.5
        ax.add_patch(Rectangle((bx, 28), 8.5, 20.0, facecolor='#0f172a', edgecolor='#38bdf8', lw=0.8))

    # Golden Treble Clef on top half
    ex._draw_music_glyph(ax, '\U0001D11E', 50.0, 50.0, scale_x=11.0, scale_y=36.0,
                         color='#fbbf24', center_x=True, zorder=5)
    fig.savefig(out_png, format='png', dpi=dpi, transparent=True, bbox_inches='tight', pad_inches=0.0)
    plt.close(fig)


ANDROID_MANIFEST_XML = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="studio.pianoscore.app"
    android:versionCode="32"
    android:versionName="3.2.0">

    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="35" />
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
    <uses-permission android:name="android.permission.CHANGE_WIFI_MULTICAST_STATE" />
    <uses-permission android:name="android.permission.RECORD_AUDIO" />

    <application
        android:label="琴谱工坊 PianoScore"
        android:icon="@mipmap/ic_launcher"
        android:roundIcon="@mipmap/ic_launcher"
        android:theme="@style/AppTheme"
        android:allowBackup="true"
        android:supportsRtl="true"
        android:resizeableActivity="true"
        android:usesCleartextTraffic="true">

        <meta-data android:name="android.max_aspect" android:value="2.6" />
        <meta-data android:name="vivo.foldable.support" android:value="true" />
        <meta-data android:name="EasyGoClient" android:value="false" />
        <property
            android:name="android.window.PROPERTY_COMPAT_ALLOW_RESIZEABLE_ACTIVITY"
            android:value="true" />

        <activity
            android:name=".MainActivity"
            android:exported="true"
            android:resizeableActivity="true"
            android:configChanges="orientation|screenSize|smallestScreenSize|screenLayout|keyboardHidden|uiMode|density|fontScale"
            android:windowSoftInputMode="adjustResize">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""

STYLES_XML = """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="AppTheme" parent="@android:style/Theme.DeviceDefault.NoActionBar">
        <item name="android:windowBackground">#0B1120</item>
        <item name="android:statusBarColor">#0B1120</item>
        <item name="android:navigationBarColor">#0B1120</item>
    </style>
</resources>
"""

MAIN_ACTIVITY_JAVA = r"""package studio.pianoscore.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintManager;
import android.util.AtomicFile;
import android.util.Base64;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

public class MainActivity extends Activity {
    static final String ORIGIN = "https://appassets.androidplatform.net";
    static final String START = ORIGIN + "/assets/web/index.html";
    private static final int REQ_IMPORT = 2001;
    private static final int REQ_EXPORT = 2002;
    private static final int REQ_RECORD_AUDIO = 2003;
    private static final int MAX_LIB_BYTES = 35 * 1024 * 1024;
    private static final int UDP_DISCOVERY_PORT = 5081;
    private static final String MCAST_GROUP = "239.255.80.80";

    private WebView webView;
    private FrameLayout rootLayout;
    private ValueCallback<Uri[]> fileCallback;
    private PermissionRequest pendingWebPermissionRequest = null;
    private final ExecutorService disk = Executors.newSingleThreadExecutor();
    private final ExecutorService netExec = Executors.newSingleThreadExecutor();
    private volatile byte[] pendingExportBytes = null;
    private volatile String lastSyncedBundlesJson = "";
    private volatile String lastSyncedVocalJson = "";

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.rgb(11, 17, 32));
        webView = new WebView(this);
        rootLayout.addView(webView, new FrameLayout.LayoutParams(-1, -1));
        setContentView(rootLayout);

        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            rootLayout.setOnApplyWindowInsetsListener((view, insets) -> {
                android.graphics.Insets safe = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime()
                );
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
                return WindowInsets.CONSUMED;
            });
            rootLayout.requestApplyInsets();
        }

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);

        webView.setBackgroundColor(Color.rgb(11, 17, 32));
        webView.addJavascriptInterface(new NativeBridge(), "PianoScoreNative");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (u != null && !"appassets.androidplatform.net".equals(u.getHost())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, u));
                    } catch (Exception e) {
                        notice("无法打开外部浏览器: " + e.getMessage());
                    }
                    return true;
                }
                return false;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if ("https".equals(u.getScheme()) && "appassets.androidplatform.net".equals(u.getHost())) {
                    String path = u.getPath();
                    if (path != null && path.startsWith("/assets/")) {
                        String assetPath = path.substring("/assets/".length());
                        try {
                            InputStream in = getAssets().open(assetPath);
                            String mime = "text/html";
                            if (assetPath.endsWith(".js")) mime = "application/javascript";
                            else if (assetPath.endsWith(".css")) mime = "text/css";
                            else if (assetPath.endsWith(".json")) mime = "application/json";
                            return new WebResourceResponse(mime, "UTF-8", in);
                        } catch (Exception e) {
                            return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", null,
                                new ByteArrayInputStream(new byte[0]));
                        }
                    }
                }
                return super.shouldInterceptRequest(view, request);
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    String[] resources = request.getResources();
                    boolean wantsAudio = false;
                    if (resources != null) {
                        for (String r : resources) {
                            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) {
                                wantsAudio = true;
                                break;
                            }
                        }
                    }
                    if (!wantsAudio) {
                        request.deny();
                        return;
                    }
                    if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                    } else {
                        if (pendingWebPermissionRequest != null) {
                            try { pendingWebPermissionRequest.deny(); } catch (Exception ignored) {}
                        }
                        pendingWebPermissionRequest = request;
                        requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, REQ_RECORD_AUDIO);
                    }
                });
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("*/*");
                try {
                    startActivityForResult(intent, REQ_IMPORT);
                } catch (ActivityNotFoundException e) {
                    fileCallback.onReceiveValue(null);
                    fileCallback = null;
                    notice("未找到系统文件选择器");
                }
                return true;
            }
        });

        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(0, this::handleBack);
        }
        webView.loadUrl(START);
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        if (Build.VERSION.SDK_INT >= 30 && rootLayout != null) {
            rootLayout.requestApplyInsets();
        }
        if (webView != null) {
            int wDp = newConfig.screenWidthDp;
            int hDp = newConfig.screenHeightDp;
            webView.evaluateJavascript(
                "window.AndroidShell?.onFoldConfigChanged(" + wDp + "," + hDp + ")", null
            );
        }
    }

    private void notice(String msg) {
        runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_LONG).show());
    }

    private static boolean isUsablePrivateIpv4(String ip) {
        if (ip == null) return false;
        String[] parts = ip.split("\\.");
        if (parts.length != 4) return false;
        try {
            int a = Integer.parseInt(parts[0]);
            int b = Integer.parseInt(parts[1]);
            if (a == 10) return true;
            if (a == 192 && b == 168) return true;
            if (a == 172 && b >= 16 && b <= 31) return true;
        } catch (NumberFormatException ignored) {
        }
        return false;
    }

    private static String readHttpUtf8(String urlStr, int timeoutMs, int maxBytes) throws Exception {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(urlStr).openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setUseCaches(false);
            if (conn.getResponseCode() != 200) return null;
            try (InputStream in = conn.getInputStream(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) != -1) {
                    out.write(buf, 0, n);
                    if (out.size() > maxBytes) return null;
                }
                return out.toString("UTF-8");
            }
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void emitLanDeviceToJs(Set<String> seenUrls, String baseUrl, String hostname, int port, int songsCount, String via) {
        if (baseUrl == null || !seenUrls.add(baseUrl)) return;
        try {
            JSONObject obj = new JSONObject();
            obj.put("url", baseUrl);
            obj.put("hostname", hostname != null && !hostname.isEmpty() ? hostname : "电脑琴谱工坊");
            obj.put("http_port", port);
            obj.put("songs_count", songsCount);
            obj.put("via", via);
            final String jsArg = JSONObject.quote(obj.toString());
            runOnUiThread(() -> {
                if (webView != null) {
                    webView.evaluateJavascript("window.AndroidShell?.onLanDeviceFound(" + jsArg + ")", null);
                }
            });
        } catch (Exception ignored) {
        }
    }

    private void probeSingleHostPing(Set<String> seenUrls, String baseUrl, int defaultPort, String viaLabel, int timeoutMs) {
        try {
            String clean = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
            String body = readHttpUtf8(clean + "/api/ping", timeoutMs, 65536);
            if (body == null) return;
            JSONObject obj = new JSONObject(body);
            if (!"PianoScoreStudio".equals(obj.optString("service"))) return;
            int rPort = obj.optInt("http_port", defaultPort);
            String hn = obj.optString("hostname", "电脑曲库");
            int sc = obj.optInt("songs_count", 0);
            emitLanDeviceToJs(seenUrls, clean, hn, rPort, sc, viaLabel);
        } catch (Exception ignored) {
        }
    }

    private void performNativeLanDiscovery(int httpPort, String cachedHostsJson) {
        final int port = httpPort > 0 ? httpPort : 5080;
        final Set<String> seenUrls = ConcurrentHashMap.newKeySet();
        WifiManager.MulticastLock mcastLock = null;

        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                mcastLock = wm.createMulticastLock("pianoscore_lan_discover");
                mcastLock.setReferenceCounted(false);
                mcastLock.acquire();
            }
        } catch (Exception ignored) {
        }

        try {
            // 1. Collect active Wi-Fi / Hotspot IPv4 addresses, broadcast targets & /24 subnets
            Set<InetAddress> bcastTargets = new HashSet<>();
            List<InetAddress> localWifiAddrs = new ArrayList<>();
            List<String> subnetPrefixes = new ArrayList<>();
            Set<String> selfIps = new HashSet<>();
            try {
                bcastTargets.add(InetAddress.getByName("255.255.255.255"));
                bcastTargets.add(InetAddress.getByName(MCAST_GROUP));
                for (NetworkInterface nif : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                    if (!nif.isUp() || nif.isLoopback() || nif.isVirtual()) continue;
                    String nName = nif.getName() != null ? nif.getName().toLowerCase() : "";
                    if (nName.startsWith("rmnet") || nName.startsWith("ccmni") || nName.startsWith("tun")
                        || nName.startsWith("ppp") || nName.startsWith("dummy") || nName.equals("meta")) {
                        continue;
                    }
                    for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                        InetAddress addr = ia.getAddress();
                        if (!(addr instanceof Inet4Address)) continue;
                        String ip = addr.getHostAddress();
                        if (!isUsablePrivateIpv4(ip)) continue;
                        selfIps.add(ip);
                        localWifiAddrs.add(addr);
                        if (ia.getBroadcast() != null) {
                            bcastTargets.add(ia.getBroadcast());
                        }
                        int lastDot = ip.lastIndexOf('.');
                        if (lastDot > 0) {
                            String prefix = ip.substring(0, lastDot);
                            if (!subnetPrefixes.contains(prefix)) subnetPrefixes.add(prefix);
                        }
                    }
                }
            } catch (Exception ignored) {
            }

            // 2. Probe any previously remembered LAN hosts immediately
            if (cachedHostsJson != null && !cachedHostsJson.isEmpty()) {
                try {
                    JSONArray arr = new JSONArray(cachedHostsJson);
                    for (int i = 0; i < Math.min(arr.length(), 8); i++) {
                        String u = arr.optString(i, "");
                        if (u.startsWith("http")) {
                            probeSingleHostPing(seenUrls, u, port, "历史连接设备", 450);
                        }
                    }
                } catch (Exception ignored) {
                }
            }

            // 3. Instant UDP Broadcast + Multicast Discovery (:5081), bound directly to Wi-Fi IPv4 (bypasses VPN TUN)
            List<InetAddress> bindCandidates = new ArrayList<>(localWifiAddrs);
            if (bindCandidates.isEmpty()) bindCandidates.add(null);
            byte[] probe = "PIANOSCORE_DISCOVER_V1".getBytes(StandardCharsets.UTF_8);
            for (InetAddress bindAddr : bindCandidates) {
                try (DatagramSocket sock = (bindAddr != null)
                        ? new DatagramSocket(new InetSocketAddress(bindAddr, 0))
                        : new DatagramSocket()) {
                    sock.setBroadcast(true);
                    sock.setSoTimeout(140);
                    for (int round = 0; round < 2; round++) {
                        for (InetAddress target : bcastTargets) {
                            try {
                                sock.send(new DatagramPacket(probe, probe.length, target, UDP_DISCOVERY_PORT));
                            } catch (Exception ignored) {
                            }
                        }
                        long deadline = System.currentTimeMillis() + 200;
                        byte[] recvBuf = new byte[2048];
                        while (System.currentTimeMillis() < deadline) {
                            try {
                                DatagramPacket pkt = new DatagramPacket(recvBuf, recvBuf.length);
                                sock.receive(pkt);
                                String reply = new String(pkt.getData(), 0, pkt.getLength(), StandardCharsets.UTF_8);
                                JSONObject obj = new JSONObject(reply);
                                if ("PianoScoreStudio".equals(obj.optString("service"))) {
                                    String senderIp = pkt.getAddress().getHostAddress();
                                    int rPort = obj.optInt("http_port", port);
                                    String hn = obj.optString("hostname", "电脑曲库");
                                    int sc = obj.optInt("songs_count", 0);
                                    if (isUsablePrivateIpv4(senderIp)) {
                                        emitLanDeviceToJs(seenUrls, "http://" + senderIp + ":" + rPort, hn, rPort, sc, "局域网广播秒连");
                                    } else {
                                        JSONArray ipsArr = obj.optJSONArray("ips");
                                        if (ipsArr != null) {
                                            for (int k = 0; k < ipsArr.length(); k++) {
                                                String candIp = ipsArr.optString(k, "");
                                                if (isUsablePrivateIpv4(candIp)) {
                                                    emitLanDeviceToJs(seenUrls, "http://" + candIp + ":" + rPort, hn, rPort, sc, "局域网广播秒连");
                                                }
                                            }
                                        }
                                    }
                                }
                            } catch (Exception timeoutOrParse) {
                                break;
                            }
                        }
                    }
                } catch (Exception ignored) {
                }
            }

            // 4. Fallback / Complement: 48-thread Parallel /24 Subnet HTTP Ping (defeats router broadcast isolation)
            if (seenUrls.isEmpty() && !subnetPrefixes.isEmpty()) {
                ExecutorService pool = Executors.newFixedThreadPool(48);
                for (int sIdx = 0; sIdx < Math.min(subnetPrefixes.size(), 2); sIdx++) {
                    final String prefix = subnetPrefixes.get(sIdx);
                    for (int hostId = 1; hostId <= 254; hostId++) {
                        final String candIp = prefix + "." + hostId;
                        if (selfIps.contains(candIp)) continue;
                        pool.execute(() -> probeSingleHostPing(
                            seenUrls, "http://" + candIp + ":" + port, port, "同网段智能搜索", 380
                        ));
                    }
                }
                pool.shutdown();
                try {
                    pool.awaitTermination(2600, TimeUnit.MILLISECONDS);
                } catch (InterruptedException ignored) {
                }
                pool.shutdownNow();
            }
        } finally {
            if (mcastLock != null && mcastLock.isHeld()) {
                try { mcastLock.release(); } catch (Exception ignored) {}
            }
            final int total = seenUrls.size();
            runOnUiThread(() -> {
                if (webView != null) {
                    webView.evaluateJavascript("window.AndroidShell?.onLanScanComplete(" + total + ")", null);
                }
            });
        }
    }

    private synchronized void writePrivate(String name, String value) throws java.io.IOException {
        AtomicFile file = new AtomicFile(new File(getFilesDir(), name));
        FileOutputStream out = null;
        try {
            out = file.startWrite();
            out.write(value.getBytes(StandardCharsets.UTF_8));
            file.finishWrite(out);
        } catch (java.io.IOException e) {
            if (out != null) file.failWrite(out);
            throw e;
        }
    }

    private synchronized String readPrivate(String name) {
        AtomicFile file = new AtomicFile(new File(getFilesDir(), name));
        try (InputStream in = file.openRead(); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
                if (out.size() > MAX_LIB_BYTES) return null;
            }
            return out.toString("UTF-8");
        } catch (java.io.IOException e) {
            return null;
        }
    }

    final class NativeBridge {
        @JavascriptInterface
        public String loadUserLibrary() {
            String data = readPrivate("user_library_v2.json");
            return data != null ? data : "";
        }

        @JavascriptInterface
        public void saveUserLibrary(String json) {
            if (json == null || json.length() > MAX_LIB_BYTES) return;
            disk.execute(() -> {
                try {
                    writePrivate("user_library_v2.json", json);
                } catch (Exception e) {
                    notice("保存曲库失败: " + e.getMessage());
                }
            });
        }

        @JavascriptInterface
        public void discoverLanDevices(int httpPort, String cachedHostsJson) {
            netExec.execute(() -> performNativeLanDiscovery(httpPort, cachedHostsJson));
        }

        @JavascriptInterface
        public void syncLanBundles(String hostUrl) {
            netExec.execute(() -> {
                try {
                    String clean = hostUrl != null ? hostUrl.trim() : "";
                    while (clean.endsWith("/")) clean = clean.substring(0, clean.length() - 1);
                    String body = readHttpUtf8(clean + "/api/all_bundles", 15000, MAX_LIB_BYTES);
                    if (body == null || body.isEmpty()) {
                        throw new java.io.IOException("Empty response");
                    }
                    lastSyncedBundlesJson = body;
                    runOnUiThread(() -> {
                        if (webView != null) {
                            webView.evaluateJavascript("window.AndroidShell?.onLanBundlesReady(true, '')", null);
                        }
                    });
                } catch (Exception e) {
                    lastSyncedBundlesJson = "";
                    final String msg = JSONObject.quote(e.getMessage() != null ? e.getMessage() : "Error");
                    runOnUiThread(() -> {
                        if (webView != null) {
                            webView.evaluateJavascript("window.AndroidShell?.onLanBundlesReady(false, " + msg + ")", null);
                        }
                    });
                }
            });
        }

        @JavascriptInterface
        public String consumeSyncedBundles() {
            String data = lastSyncedBundlesJson;
            lastSyncedBundlesJson = "";
            return data != null ? data : "";
        }

        @JavascriptInterface
        public String loadVocalLibrary() {
            String data = readPrivate("user_vocal_library_v1.json");
            return data != null ? data : "";
        }

        @JavascriptInterface
        public void saveVocalLibrary(String json) {
            if (json == null || json.length() > MAX_LIB_BYTES) return;
            disk.execute(() -> {
                try {
                    writePrivate("user_vocal_library_v1.json", json);
                } catch (Exception e) {
                    notice("保存声乐谱库失败: " + e.getMessage());
                }
            });
        }

        @JavascriptInterface
        public void syncLanVocalLibrary(String hostUrl) {
            netExec.execute(() -> {
                try {
                    String clean = hostUrl != null ? hostUrl.trim() : "";
                    while (clean.endsWith("/")) clean = clean.substring(0, clean.length() - 1);
                    String body = readHttpUtf8(clean + "/api/vocal_all", 20000, MAX_LIB_BYTES);
                    if (body == null || body.isEmpty()) {
                        throw new java.io.IOException("Empty vocal response");
                    }
                    lastSyncedVocalJson = body;
                    runOnUiThread(() -> {
                        if (webView != null) {
                            webView.evaluateJavascript("window.AndroidShell?.onLanVocalReady(true, '')", null);
                        }
                    });
                } catch (Exception e) {
                    lastSyncedVocalJson = "";
                    final String msg = JSONObject.quote(e.getMessage() != null ? e.getMessage() : "Error");
                    runOnUiThread(() -> {
                        if (webView != null) {
                            webView.evaluateJavascript("window.AndroidShell?.onLanVocalReady(false, " + msg + ")", null);
                        }
                    });
                }
            });
        }

        @JavascriptInterface
        public String consumeSyncedVocalLibrary() {
            String data = lastSyncedVocalJson;
            lastSyncedVocalJson = "";
            return data != null ? data : "";
        }

        @JavascriptInterface
        public void openExternalUrl(String url) {
            if (url == null || !url.startsWith("http")) return;
            runOnUiThread(() -> {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                } catch (Exception e) {
                    notice("无法打开外部网页: " + e.getMessage());
                }
            });
        }

        @JavascriptInterface
        public void saveDocument(String filename, String payload, boolean isBase64, String mimeType) {
            if (payload == null) return;
            runOnUiThread(() -> {
                try {
                    if (isBase64) {
                        pendingExportBytes = Base64.decode(payload, Base64.DEFAULT);
                    } else {
                        pendingExportBytes = payload.getBytes(StandardCharsets.UTF_8);
                    }
                    Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT)
                        .addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(mimeType != null && !mimeType.isEmpty() ? mimeType : "application/octet-stream");
                    intent.putExtra(Intent.EXTRA_TITLE, filename);
                    startActivityForResult(intent, REQ_EXPORT);
                } catch (Exception e) {
                    pendingExportBytes = null;
                    notice("无法创建导出文件: " + e.getMessage());
                }
            });
        }

        @JavascriptInterface
        public void printSheet(String title) {
            runOnUiThread(() -> {
                try {
                    PrintManager pm = (PrintManager) getSystemService(Context.PRINT_SERVICE);
                    String jobName = "PianoScore_" + (title != null ? title : "Sheet");
                    PrintDocumentAdapter adapter = webView.createPrintDocumentAdapter(jobName);
                    pm.print(jobName, adapter, new PrintAttributes.Builder().build());
                } catch (Exception e) {
                    notice("无法启动打印/PDF服务: " + e.getMessage());
                }
            });
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_RECORD_AUDIO && pendingWebPermissionRequest != null) {
            PermissionRequest req = pendingWebPermissionRequest;
            pendingWebPermissionRequest = null;
            boolean granted = grantResults != null && grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            if (granted) {
                req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            } else {
                req.deny();
                notice("未授予麦克风权限，实时音准仪暂不可用");
            }
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == REQ_IMPORT) {
            if (fileCallback != null) {
                Uri[] uris = (res == RESULT_OK && data != null && data.getData() != null)
                    ? new Uri[]{data.getData()} : null;
                fileCallback.onReceiveValue(uris);
                fileCallback = null;
            }
        } else if (req == REQ_EXPORT) {
            byte[] bytesToSave = pendingExportBytes;
            pendingExportBytes = null;
            if (res == RESULT_OK && data != null && data.getData() != null && bytesToSave != null) {
                Uri dest = data.getData();
                disk.execute(() -> {
                    try (OutputStream out = getContentResolver().openOutputStream(dest, "wt")) {
                        if (out == null) throw new java.io.IOException("无法打开目标文件");
                        out.write(bytesToSave);
                        notice("✓ 文件已保存到手机");
                    } catch (Exception e) {
                        notice("导出失败: " + e.getMessage());
                    }
                });
            }
        }
    }

    @SuppressLint("GestureBackNavigation")
    @Override
    public void onBackPressed() {
        handleBack();
    }

    private void handleBack() {
        webView.evaluateJavascript("window.AndroidShell?.onBack() === true", result -> {
            if ("true".equals(result)) return;
            if (webView.canGoBack()) {
                webView.goBack();
                return;
            }
            new AlertDialog.Builder(this)
                .setTitle("退出琴谱工坊？")
                .setMessage("你导入的所有曲谱已自动保存在本地曲库中。")
                .setNegativeButton("继续练琴", null)
                .setPositiveButton("退出", (d, w) -> finish())
                .show();
        });
    }

    @Override
    protected void onPause() {
        if (webView != null) {
            webView.evaluateJavascript("window.AndroidShell?.pause()", null);
        }
        super.onPause();
    }
}
"""


def build_apk(force_retranscribe: bool = True, clean_release: bool = False) -> Path:
    # 1. Build standalone HTML (clean_release=True embeds only royalty-free public-domain demo scores)
    if clean_release:
        DIST_DIR.mkdir(parents=True, exist_ok=True)
        html_out = DIST_DIR / 'PianoScore_Mobile_Offline_App.html'
        final_apk = DIST_DIR / 'PianoScore_Studio_v3.2.0.apk'
    else:
        html_out = studio_app.OFFLINE_HTML_PATH
        final_apk = studio_app.APK_OUTPUT_PATH

    standalone_html_path = studio_app.build_standalone_offline_html(
        force_retranscribe=force_retranscribe,
        clean_release=clean_release,
        out_path=html_out,
    )

    # 2. Prepare clean APK build workspace
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    res_dir = BUILD_DIR / 'res'
    (res_dir / 'mipmap').mkdir(parents=True, exist_ok=True)
    (res_dir / 'values').mkdir(parents=True, exist_ok=True)
    assets_web = BUILD_DIR / 'assets/web'
    assets_web.mkdir(parents=True, exist_ok=True)
    java_dir = BUILD_DIR / 'java/studio/pianoscore/app'
    java_dir.mkdir(parents=True, exist_ok=True)
    classes_dir = BUILD_DIR / 'classes'
    classes_dir.mkdir(parents=True, exist_ok=True)

    # Write Android resources, manifest, assets, and Java activity
    generate_app_icon(res_dir / 'mipmap/ic_launcher.png', size_px=192)
    (res_dir / 'values/styles.xml').write_text(STYLES_XML, encoding='utf-8')
    manifest_path = BUILD_DIR / 'AndroidManifest.xml'
    manifest_path.write_text(ANDROID_MANIFEST_XML, encoding='utf-8')
    shutil.copy2(standalone_html_path, assets_web / 'index.html')
    java_file = java_dir / 'MainActivity.java'
    java_file.write_text(MAIN_ACTIVITY_JAVA, encoding='utf-8')

    # 3. Compile resources with aapt2
    compiled_res_zip = BUILD_DIR / 'compiled_res.zip'
    subprocess.run([
        str(AAPT2), 'compile', '--dir', str(res_dir), '-o', str(compiled_res_zip)
    ], check=True)

    unaligned_apk = BUILD_DIR / 'unaligned.apk'
    r_java_dir = BUILD_DIR / 'java'
    subprocess.run([
        str(AAPT2), 'link',
        '-I', str(ANDROID_JAR),
        '--manifest', str(manifest_path),
        '-A', str(BUILD_DIR / 'assets'),
        '--java', str(r_java_dir),
        '-o', str(unaligned_apk),
        str(compiled_res_zip),
    ], check=True)

    # 4. Compile Java sources (MainActivity.java + R.java) with OpenJDK javac
    javac_bin = find_javac()
    r_java_file = r_java_dir / 'studio/pianoscore/app/R.java'
    subprocess.run([
        str(javac_bin),
        '--release', '11',
        '-cp', str(ANDROID_JAR),
        '-d', str(classes_dir),
        str(java_file),
        str(r_java_file),
    ], check=True)

    # 5. Convert .class files to classes.dex with d8
    class_files = [str(p) for p in classes_dir.rglob('*.class')]
    d8_env = os.environ.copy()
    d8_env['PATH'] = f"{javac_bin.parent}:{d8_env.get('PATH', '')}"
    subprocess.run([
        str(D8),
        '--min-api', '24',
        '--lib', str(ANDROID_JAR),
        '--output', str(BUILD_DIR),
        *class_files,
    ], check=True, env=d8_env)

    # 6. Add classes.dex into unaligned.apk
    with zipfile.ZipFile(unaligned_apk, 'a', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(BUILD_DIR / 'classes.dex', arcname='classes.dex')

    # 7. Align with zipalign
    aligned_apk = BUILD_DIR / 'aligned.apk'
    subprocess.run([
        str(ZIPALIGN), '-f', '-p', '4', str(unaligned_apk), str(aligned_apk)
    ], check=True)

    # 8. Sign with apksigner
    SIGN_DIR.mkdir(parents=True, exist_ok=True)
    keystore = SIGN_DIR / 'pianoscore.p12'
    ks_pass = 'pianoscore2026'
    keytool_bin = shutil.which('keytool') or str(javac_bin.parent / 'keytool')
    if not keystore.exists():
        subprocess.run([
            keytool_bin, '-genkeypair',
            '-keystore', str(keystore),
            '-storetype', 'PKCS12',
            '-storepass', ks_pass,
            '-keypass', ks_pass,
            '-alias', 'pianoscore',
            '-keyalg', 'RSA',
            '-keysize', '2048',
            '-validity', '10000',
            '-dname', 'CN=Piano Score Studio, OU=Music, O=PianoScore, C=CN',
        ], check=True)

    subprocess.run([
        str(APKSIGNER), 'sign',
        '--ks', str(keystore),
        '--ks-pass', f'pass:{ks_pass}',
        '--key-pass', f'pass:{ks_pass}',
        '--out', str(final_apk),
        str(aligned_apk),
    ], check=True, env=d8_env)

    # 9. Verify APK signature & dump badging
    subprocess.run([str(APKSIGNER), 'verify', '--verbose', str(final_apk)], check=True, env=d8_env)
    badging = subprocess.check_output([str(AAPT), 'dump', 'badging', str(final_apk)], text=True)
    first_line = badging.splitlines()[0] if badging else ''
    print(f'[APK Builder] Verified Signed Android APK -> {final_apk} ({final_apk.stat().st_size / 1024:.1f} KB)')
    print(f'[APK Builder] Badging: {first_line}')
    return final_apk


def main() -> None:
    parser = argparse.ArgumentParser(description='Build Piano Score Studio Offline HTML & Signed Android APK')
    parser.add_argument('--force', action='store_true', help='Force re-transcription of local preset songs')
    parser.add_argument(
        '--clean-release',
        action='store_true',
        help='Build public-domain-only open-source release assets in dist/ without local user songs',
    )
    args = parser.parse_args()
    build_apk(force_retranscribe=args.force, clean_release=args.clean_release)


if __name__ == '__main__':
    main()
