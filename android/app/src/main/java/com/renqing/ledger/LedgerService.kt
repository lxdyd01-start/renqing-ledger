package com.renqing.ledger

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import com.chaquo.python.AndroidPlatform
import com.chaquo.python.Python
import java.io.File

/** 前台服务：在后台线程里启动 Python/uvicorn，常驻通知保证进程不被系统回收。 */
class LedgerService : Service() {

    companion object {
        private const val TAG = "RQLedgerService"
        private const val CHANNEL_ID = "rq_ledger_channel"
        private const val NOTIFY_ID = 1
        const val ACTION_STOP = "com.renqing.ledger.STOP"
    }

    private var pyThread: Thread? = null

    private fun statusFile(): File = File(filesDir, "rq_data/boot_status.txt")

    private fun writeStatus(msg: String) {
        try {
            val f = statusFile()
            f.parentFile?.mkdirs()
            f.writeText(msg)
        } catch (e: Exception) {
            Log.w(TAG, "写状态文件失败", e)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopPython()
            sendBroadcast(Intent(MainActivity.ACTION_FINISH))
            stopForeground(true)
            stopSelf()
            return START_NOT_STICKY
        }

        createChannel()
        startForeground(NOTIFY_ID, buildNotification())

        // Chaquopy 的 Python 初始化 + uvicorn.run 是阻塞的，必须放后台线程
        if (pyThread == null || pyThread?.isAlive != true) {
            pyThread = Thread {
                try {
                    // PyApplication 已在 Application.onCreate 初始化 Python；
                    // 此处兜底，保证任何情况下都以 AndroidPlatform 启动（幂等）。
                    if (!Python.isStarted()) {
                        Python.start(AndroidPlatform(applicationContext))
                    }
                    val filesDirPath = applicationContext.filesDir.absolutePath
                    val py = Python.getInstance()
                    py.getModule("run_mobile").callAttr("main", filesDirPath)
                } catch (e: Exception) {
                    Log.e(TAG, "启动 Python 服务失败", e)
                    writeStatus("启动失败：\n${e.stackTraceToString()}")
                }
            }.apply { isDaemon = true; start() }
        }
        return START_STICKY
    }

    private fun stopPython() {
        try {
            if (Python.isStarted()) {
                Python.getInstance().getModule("run_mobile").callAttr("stop")
            }
        } catch (e: Exception) {
            Log.w(TAG, "停止 Python 服务时出错", e)
        }
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                val channel = NotificationChannel(
                    CHANNEL_ID, "人情帐后台服务", NotificationManager.IMPORTANCE_LOW)
                channel.description = "保持人情帐在后台运行，供本机浏览器访问"
                nm.createNotificationChannel(channel)
            }
        }
    }

    private fun buildNotification(): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or
            (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0)
        val openPi = PendingIntent.getActivity(this, 0, openIntent, flags)
        val stopPi = PendingIntent.getService(
            this, 1, Intent(this, LedgerService::class.java).setAction(ACTION_STOP), flags)

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_agenda)
            .setContentTitle("人情帐正在运行")
            .setContentText("点此打开账本 · 端口 8765")
            .setContentIntent(openPi)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "退出程序", stopPi)
            .setOngoing(true)
            .build()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        stopPython()
        super.onDestroy()
    }
}
