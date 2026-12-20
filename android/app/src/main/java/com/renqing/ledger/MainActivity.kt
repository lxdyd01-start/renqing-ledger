package com.renqing.ledger

import android.Manifest
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.util.Base64
import android.view.View
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var statusText: TextView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private lateinit var filePicker: ActivityResultLauncher<Intent>
    private var finishReceiver: BroadcastReceiver? = null

    companion object {
        const val BASE_URL = "http://127.0.0.1:8765"
        const val ACTION_FINISH = "com.renqing.ledger.FINISH"
        const val REQ_NOTIF = 2001
        const val REQ_STORAGE = 2002
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        webView = WebView(this)
        statusText = TextView(this).apply {
            text = "家庭随礼帐簿启动中…（首次启动约需 10–30 秒）"
            textSize = 16f
            setPadding(48, 48, 48, 48)
        }
        // 先显示状态文字，避免启动期间是纯空白画面
        setContentView(statusText)

        configureWebView()

        filePicker = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val uris: Array<Uri>? = if (result.resultCode == Activity.RESULT_OK) {
                result.data?.clipData?.let { clip ->
                    Array(clip.itemCount) { i -> clip.getItemAt(i).uri }
                } ?: result.data?.data?.let { arrayOf(it) }
            } else null
            filePathCallback?.onReceiveValue(uris)
            filePathCallback = null
        }

        // 监听服务发出的退出广播
        finishReceiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) {
                finish()
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(finishReceiver, IntentFilter(ACTION_FINISH), Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(finishReceiver, IntentFilter(ACTION_FINISH))
        }

        requestPermissionsIfNeeded()

        // 先起后台服务（内部启动 uvicorn），随后轮询健康接口再加载页面
        startForegroundService(Intent(this, LedgerService::class.java))
        waitForServerAndLoad()
    }

    private fun configureWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = true
            allowContentAccess = true
            loadWithOverviewMode = true
            useWideViewPort = true
            cacheMode = WebSettings.LOAD_NO_CACHE
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val url = request?.url?.toString() ?: return false
                return if (url.startsWith(BASE_URL)) {
                    false
                } else {
                    try { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } catch (_: Exception) {}
                    true
                }
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                params: FileChooserParams?
            ): Boolean {
                filePathCallback?.onReceiveValue(null)
                filePathCallback = callback
                val intent = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    type = "*/*" // .xls/.xlsx 的 MIME 各家不一，放开由用户选择
                }
                filePicker.launch(intent)
                return true
            }
        }
        webView.addJavascriptInterface(ExportBridge(), "Android")
    }

    /** 供网页导出 Excel 时调用：把 base64 data URL 保存到系统下载目录。 */
    inner class ExportBridge {
        /** 供页面识别安卓系统字体缩放，只调整布局，不覆盖用户的字号设置。 */
        @android.webkit.JavascriptInterface
        fun fontScale(): Float = resources.configuration.fontScale

        @android.webkit.JavascriptInterface
        fun saveExcel(name: String, dataUrl: String) {
            try {
                val pure = dataUrl.substringAfter(",", dataUrl)
                val bytes = Base64.decode(pure, Base64.DEFAULT)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    val values = android.content.ContentValues().apply {
                        put(MediaStore.Downloads.DISPLAY_NAME, name)
                        put(MediaStore.Downloads.MIME_TYPE,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                        put(MediaStore.Downloads.RELATIVE_PATH,
                            android.os.Environment.DIRECTORY_DOWNLOADS)
                    }
                    val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                    if (uri == null) throw Exception("无法创建下载文件")
                    contentResolver.openOutputStream(uri)?.use { it.write(bytes) }
                } else {
                    val dir = android.os.Environment.getExternalStoragePublicDirectory(
                        android.os.Environment.DIRECTORY_DOWNLOADS)
                    dir.mkdirs()
                    File(dir, name).writeBytes(bytes)
                }
                runOnUiThread { Toast.makeText(this@MainActivity, "已保存到下载目录：$name", Toast.LENGTH_SHORT).show() }
            } catch (e: Exception) {
                runOnUiThread { Toast.makeText(this@MainActivity, "保存失败：${e.message}", Toast.LENGTH_LONG).show() }
            }
        }
    }

    private fun readStatus(): String {
        return try {
            val f = File(filesDir, "rq_data/boot_status.txt")
            if (f.exists()) f.readText().take(600) else ""
        } catch (_: Exception) {
            ""
        }
    }

    private fun waitForServerAndLoad() {
        Thread {
            val deadline = System.currentTimeMillis() + 120_000
            var ok = false
            var lastStatus = ""
            while (System.currentTimeMillis() < deadline) {
                // 实时把 Python 侧写入的启动阶段显示在状态文字上
                val s = readStatus()
                if (s.isNotEmpty() && s != lastStatus) {
                    lastStatus = s
                    runOnUiThread { statusText.text = s }
                }
                try {
                    val conn = URL("$BASE_URL/api/health").openConnection() as HttpURLConnection
                    conn.connectTimeout = 1000
                    conn.readTimeout = 1000
                    if (conn.responseCode == 200) {
                        ok = true
                        break
                    }
                } catch (_: Exception) {
                }
                Thread.sleep(400)
            }
            runOnUiThread {
                if (ok) {
                    setContentView(webView)
                    webView.loadUrl(BASE_URL)
                } else {
                    val detail = readStatus()
                    statusText.text = if (detail.isNotEmpty()) {
                        "启动失败（服务 120 秒内未就绪）：\n\n$detail"
                    } else {
                        "启动失败：服务未就绪，且未获取到详细日志。\n请关闭后重新打开应用。"
                    }
                    setContentView(statusText)
                }
            }
        }.start()
    }

    private fun requestPermissionsIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_NOTIF)
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE)
            != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_STORAGE)
        }
    }

    override fun onBackPressed() {
        if (webView.canGoBack()) webView.goBack() else super.onBackPressed()
    }

    override fun onDestroy() {
        finishReceiver?.let {
            try { unregisterReceiver(it) } catch (_: Exception) {}
        }
        super.onDestroy()
    }
}
