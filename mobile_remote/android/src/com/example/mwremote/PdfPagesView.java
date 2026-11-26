package com.example.mwremote;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.pdf.PdfRenderer;
import android.os.ParcelFileDescriptor;
import android.util.LruCache;
import android.view.GestureDetector;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;
import android.widget.OverScroller;
import java.io.File;
import java.io.IOException;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Continuous vertical PDF pages with pinch/double-tap zoom, pan and fling; pages render lazily off the UI thread. */
final class PdfPagesView extends View {
    interface Listener { void onPage(int current, int total); }
    interface OpenListener { void onOpened(Exception error, int count); }

    private static final float MAX_ZOOM = 5f;
    private static final long MAX_PAGE_PIXELS = 6L * 1024 * 1024;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Paint pagePaint = new Paint(Paint.FILTER_BITMAP_FLAG | Paint.ANTI_ALIAS_FLAG);
    private final Paint blank = new Paint();
    private final Paint shadow = new Paint();
    private final OverScroller scroller;
    private final GestureDetector gestures;
    private final ScaleGestureDetector scaling;
    private final LruCache<Integer, Bitmap> cache;
    private final Map<Integer, Float> cacheZoom = new HashMap<>();
    private final Set<Integer> pending = new HashSet<>();
    private final Set<Integer> failed = new HashSet<>();
    private final Paint errorPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float density;
    private PdfRenderer renderer;
    private ParcelFileDescriptor descriptor;
    private float[] ratio = new float[0];  // page height / width
    private float[] tops = new float[0];   // page tops at zoom 1, in px
    private float pageWidth, contentHeight, margin, gap;
    private float zoom = 1f, offX, offY;
    private volatile boolean closed;
    private int generation;
    private int lastPage = -1;
    private Listener listener;

    PdfPagesView(Context context) {
        super(context);
        density = context.getResources().getDisplayMetrics().density;
        margin = 8 * density;
        gap = 10 * density;
        blank.setColor(Color.WHITE);
        shadow.setColor(Color.argb(40, 0, 0, 0));
        errorPaint.setColor(Color.DKGRAY);
        errorPaint.setTextSize(15 * density);
        errorPaint.setTextAlign(Paint.Align.CENTER);
        setBackgroundColor(Color.rgb(232, 234, 238));
        scroller = new OverScroller(context);
        int memory = (int) (Runtime.getRuntime().maxMemory() / 1024 / 4);
        cache = new LruCache<Integer, Bitmap>(memory) {
            @Override protected int sizeOf(Integer key, Bitmap value) { return value.getByteCount() / 1024; }
            @Override protected void entryRemoved(boolean evicted, Integer key, Bitmap old, Bitmap replacement) { cacheZoom.remove(key); }
        };
        gestures = new GestureDetector(context, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent e) { scroller.forceFinished(true); return true; }
            @Override public boolean onScroll(MotionEvent a, MotionEvent b, float dx, float dy) { moveBy(dx, dy); return true; }
            @Override public boolean onFling(MotionEvent a, MotionEvent b, float vx, float vy) {
                scroller.fling(Math.round(offX), Math.round(offY), Math.round(-vx), Math.round(-vy), 0, Math.round(maxX()), 0, Math.round(maxY()));
                postInvalidateOnAnimation();
                return true;
            }
            @Override public boolean onDoubleTap(MotionEvent e) { zoomTo(zoom > 1.2f ? 1f : 2.5f, e.getX(), e.getY()); return true; }
        });
        scaling = new ScaleGestureDetector(context, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
            @Override public boolean onScale(ScaleGestureDetector d) { zoomTo(zoom * d.getScaleFactor(), d.getFocusX(), d.getFocusY()); return true; }
            @Override public void onScaleEnd(ScaleGestureDetector d) { invalidate(); }
        });
    }

    void setListener(Listener listener) { this.listener = listener; }

    /** Construction/page metadata can be slow too; keep all PdfRenderer work off the UI thread. */
    void open(File file, OpenListener opened) {
        worker.execute(() -> {
            float[] dimensions = null;
            Exception failure = null;
            try {
                if (file == null) throw new IOException("missing");
                descriptor = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
                renderer = new PdfRenderer(descriptor);
                int count = renderer.getPageCount();
                if (count < 1) throw new IOException("empty PDF");
                dimensions = new float[count];
                for (int i = 0; i < count; i++) {
                    try (PdfRenderer.Page page = renderer.openPage(i)) {
                        dimensions[i] = page.getWidth() > 0 ? (float) page.getHeight() / page.getWidth() : 1.414f;
                    }
                }
            } catch (IOException | RuntimeException e) {
                failure = e;
            } catch (OutOfMemoryError e) {
                failure = new IOException("PDF is too large to open", e);
            }
            if (failure != null) {
                try { if (renderer != null) renderer.close(); } catch (RuntimeException ignored) {}
                try { if (descriptor != null) descriptor.close(); } catch (IOException ignored) {}
                renderer = null;
                descriptor = null;
            }
            float[] ready = dimensions;
            Exception error = failure;
            post(() -> {
                if (closed) return;
                if (error != null) { opened.onOpened(error, 0); return; }
                ratio = ready;
                layoutPages();
                invalidate();
                opened.onOpened(null, ratio.length);
            });
        });
    }

    int pageCount() { return ratio.length; }

    int currentPage() { return Math.max(0, lastPage); }

    boolean goToPage(int index) {
        if (closed || index < 0 || index >= ratio.length) return false;
        scroller.forceFinished(true);
        offY = Math.max(0, (tops[index] - gap) * zoom);
        clamp();
        invalidate();
        return true;
    }

    private void layoutPages() {
        pageWidth = Math.max(1, getWidth() - 2 * margin);
        tops = new float[ratio.length];
        float y = gap;
        for (int i = 0; i < ratio.length; i++) { tops[i] = y; y += pageWidth * ratio[i] + gap; }
        contentHeight = y;
        clamp();
    }

    @Override protected void onSizeChanged(int w, int h, int oldw, int oldh) {
        super.onSizeChanged(w, h, oldw, oldh);
        float center = oldh > 0 && contentHeight > 0 ? (offY + oldh / 2f) / (contentHeight * zoom) : 0;
        layoutPages();
        generation++;
        failed.clear();
        cache.evictAll();
        if (center > 0) { offY = center * contentHeight * zoom - h / 2f; clamp(); }
    }

    private float maxX() { return Math.max(0, getWidth() * zoom - getWidth()); }
    private float maxY() { return Math.max(0, contentHeight * zoom - getHeight()); }

    private void clamp() {
        offX = Math.max(0, Math.min(offX, maxX()));
        offY = Math.max(0, Math.min(offY, maxY()));
    }

    private void moveBy(float dx, float dy) { offX += dx; offY += dy; clamp(); invalidate(); }

    private void zoomTo(float target, float fx, float fy) {
        float next = Math.max(1f, Math.min(MAX_ZOOM, target));
        if (Math.abs(next - zoom) > 0.01f) failed.clear();
        float cx = (fx + offX) / zoom, cy = (fy + offY) / zoom;
        zoom = next;
        offX = cx * zoom - fx;
        offY = cy * zoom - fy;
        clamp();
        invalidate();
    }

    @Override public boolean onTouchEvent(MotionEvent event) {
        boolean handled = scaling.onTouchEvent(event);
        if (!scaling.isInProgress()) handled = gestures.onTouchEvent(event) || handled;
        return handled || super.onTouchEvent(event);
    }

    @Override public void computeScroll() {
        if (scroller.computeScrollOffset()) {
            offX = scroller.getCurrX();
            offY = scroller.getCurrY();
            clamp();
            postInvalidateOnAnimation();
        }
    }

    private static float bucket(float zoom) {
        float[] steps = {1f, 1.5f, 2f, 3f, 4f, 5f};
        for (float step : steps) if (zoom <= step + 0.05f) return step;
        return MAX_ZOOM;
    }

    @Override protected void onDraw(Canvas canvas) {
        if (renderer == null || ratio.length == 0) return;
        float top = offY / zoom, bottom = (offY + getHeight()) / zoom;
        float want = bucket(zoom);
        int center = -1;
        float middle = (offY + getHeight() / 2f) / zoom;
        for (int i = 0; i < ratio.length; i++) {
            float pageTop = tops[i], pageBottom = pageTop + pageWidth * ratio[i];
            if (middle >= pageTop - gap && middle <= pageBottom + gap / 2) center = i;
            if (pageBottom < top || pageTop > bottom) continue;
            RectF rect = new RectF(margin * zoom - offX, pageTop * zoom - offY, (margin + pageWidth) * zoom - offX, pageBottom * zoom - offY);
            canvas.drawRect(rect.left + 2 * density, rect.top + 2 * density, rect.right + 2 * density, rect.bottom + 2 * density, shadow);
            canvas.drawRect(rect, blank);
            Bitmap bitmap = cache.get(i);
            if (bitmap != null) canvas.drawBitmap(bitmap, null, rect, pagePaint);
            Float have = cacheZoom.get(i);
            if (failed.contains(i) && bitmap == null)
                canvas.drawText("此页暂时无法渲染", getWidth() / 2f, Math.max(30 * density, Math.min(getHeight() / 2f, rect.centerY())), errorPaint);
            if (!failed.contains(i) && (bitmap == null || have == null || have < want) && !scaling.isInProgress()) render(i, want);
        }
        if (center >= 0 && center != lastPage && listener != null) { lastPage = center; listener.onPage(center + 1, ratio.length); }
    }

    private void render(int index, float level) {
        if (pending.contains(index) || closed) return;
        pending.add(index);
        final int expectedGeneration = generation;
        // Cap the bitmap width so deep zoom on large pages stays within memory.
        float pixelsWidth = (float) Math.sqrt(MAX_PAGE_PIXELS / Math.max(0.001f, ratio[index]));
        int width = Math.max(1, Math.round(Math.min(Math.min(pageWidth * level, getWidth() * 3f), pixelsWidth)));
        int height = Math.max(1, Math.round(width * ratio[index]));
        worker.execute(() -> {
            Bitmap bitmap = null;
            try {
                if (closed) return;
                bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
                bitmap.eraseColor(Color.WHITE);
                try (PdfRenderer.Page page = renderer.openPage(index)) {
                    page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
                }
            } catch (RuntimeException | OutOfMemoryError e) {
                if (bitmap != null) bitmap.recycle();
                bitmap = null;
            }
            Bitmap done = bitmap;
            post(() -> {
                pending.remove(index);
                if (closed || expectedGeneration != generation) {
                    if (done != null) done.recycle();
                    if (!closed) invalidate();
                    return;
                }
                if (done != null) { cache.put(index, done); cacheZoom.put(index, level); }
                else failed.add(index);
                invalidate();
            });
        });
    }

    void close() {
        if (closed) return;
        closed = true;
        worker.execute(() -> {
            try { if (renderer != null) renderer.close(); } catch (RuntimeException ignored) {}
            try { if (descriptor != null) descriptor.close(); } catch (IOException ignored) {}
        });
        worker.shutdown();
        cache.evictAll();
    }
}
