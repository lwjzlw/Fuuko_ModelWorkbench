package com.example.mwlocal;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.media.ExifInterface;
import android.util.Base64;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.channels.Channels;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;

/** Decode once, orient and flatten onto a fresh white canvas, then send only re-encoded pixels. */
final class ImageAttachment {
    private static final int MAX_EDGE = 1600;
    private static final String PREFIX = "data:image/jpeg;base64,";
    private static final int MAX_JPEG = (1536 * 1024 - PREFIX.length()) / 4 * 3;

    private ImageAttachment() {}

    // Serialize decodes to bound native bitmap memory even if several chats attach images at once.
    static synchronized JSONObject read(File root, String path) throws Exception {
        Path file = LocalTools.resolve(root, path).toPath();
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS))
            throw new IOException("请选择项目中的普通图片文件");
        try (FileChannel channel = FileChannel.open(file, StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS)) {
            if (channel.size() > 32L * 1024 * 1024) throw new IOException("图片文件不能超过 32 MiB");
            BitmapFactory.Options opt = new BitmapFactory.Options();
            opt.inJustDecodeBounds = true;
            BitmapFactory.decodeStream(rewind(channel), null, opt);
            if (!"image/jpeg".equals(opt.outMimeType) && !"image/png".equals(opt.outMimeType)
                    && !"image/webp".equals(opt.outMimeType))
                throw new IOException("请选择 JPEG、PNG 或 WebP 图片");
            int w = opt.outWidth, h = opt.outHeight;
            if (w < 1 || h < 1 || Math.max(w, h) > 32768 || (long)w * h > 120000000L)
                throw new IOException("图片尺寸无效或过大，请先缩小图片");

            int orientation = ExifInterface.ORIENTATION_NORMAL;
            try {
                orientation = new ExifInterface(rewind(channel)).getAttributeInt(
                        ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL);
            } catch (IOException | RuntimeException ignored) {
                // Some Android releases cannot read orientation from PNG or WebP.
            }
            opt.inJustDecodeBounds = false;
            opt.inScaled = false;
            opt.inPreferredConfig = Bitmap.Config.ARGB_8888;
            opt.inSampleSize = 1;
            while (Math.max(w, h) >= MAX_EDGE * 2 * opt.inSampleSize
                    || (long)w * h > 6000000L * opt.inSampleSize * opt.inSampleSize)
                opt.inSampleSize *= 2;
            Bitmap source = BitmapFactory.decodeStream(rewind(channel), null, opt);
            if (source == null) throw new IOException("无法解码图片，请检查文件是否完整");
            try {
                return render(source, orientation);
            } finally {
                source.recycle();
            }
        }
    }

    private static InputStream rewind(FileChannel channel) throws IOException {
        // Each decoder starts on the same open file, independent of read-ahead by the last decoder.
        channel.position(0);
        return new BufferedInputStream(Channels.newInputStream(channel), 32768);
    }

    private static JSONObject render(Bitmap source, int orientation) throws Exception {
        int w = source.getWidth(), h = source.getHeight();
        boolean swap = orientation >= ExifInterface.ORIENTATION_TRANSPOSE
                && orientation <= ExifInterface.ORIENTATION_ROTATE_270;
        Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.DITHER_FLAG);
        JpegBuffer encoded = new JpegBuffer();
        for (int edge = Math.min(MAX_EDGE, Math.max(w, h)); edge > 0; edge = edge * 3 / 4) {
            float scale = edge / (float)Math.max(w, h);
            int width = Math.max(1, Math.round((swap ? h : w) * scale));
            int height = Math.max(1, Math.round((swap ? w : h) * scale));
            Bitmap target = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
            try {
                Canvas canvas = new Canvas(target);
                canvas.drawColor(Color.WHITE);
                Matrix transform = new Matrix();
                transform.setTranslate(-w / 2f, -h / 2f);
                switch (orientation) {
                    case ExifInterface.ORIENTATION_FLIP_HORIZONTAL: transform.postScale(-1, 1); break;
                    case ExifInterface.ORIENTATION_ROTATE_180: transform.postRotate(180); break;
                    case ExifInterface.ORIENTATION_FLIP_VERTICAL: transform.postScale(1, -1); break;
                    case ExifInterface.ORIENTATION_TRANSPOSE:
                        transform.postRotate(90); transform.postScale(-1, 1); break;
                    case ExifInterface.ORIENTATION_ROTATE_90: transform.postRotate(90); break;
                    case ExifInterface.ORIENTATION_TRANSVERSE:
                        transform.postRotate(-90); transform.postScale(-1, 1); break;
                    case ExifInterface.ORIENTATION_ROTATE_270: transform.postRotate(-90); break;
                }
                transform.postScale(width / (float)(swap ? h : w), height / (float)(swap ? w : h));
                transform.postTranslate(width / 2f, height / 2f);
                canvas.drawBitmap(source, transform, paint);
                for (int quality : new int[]{94, 90, 85, 80, 74}) {
                    encoded.reset();
                    if (!target.compress(Bitmap.CompressFormat.JPEG, quality, encoded))
                        throw new IOException("无法编码图片");
                    if (!encoded.overflow)
                        return new JSONObject().put("url", encoded.url()).put("width", width).put("height", height);
                }
            } finally {
                target.recycle();
            }
        }
        throw new IOException("图片压缩后仍过大");
    }

    /** Discard excess bytes during quality trials; even the full data URL must fit in 1.5 MiB. */
    private static final class JpegBuffer extends ByteArrayOutputStream {
        boolean overflow;
        JpegBuffer() { super(MAX_JPEG); }
        @Override public void reset() { super.reset(); overflow = false; }
        @Override public void write(byte[] data, int off, int len) {
            if (len > MAX_JPEG - count) overflow = true;
            if (!overflow) super.write(data, off, len);
        }
        @Override public void write(int b) {
            if (count == MAX_JPEG) overflow = true;
            if (!overflow) super.write(b);
        }
        String url() { return PREFIX + Base64.encodeToString(buf, 0, count, Base64.NO_WRAP); }
    }
}
