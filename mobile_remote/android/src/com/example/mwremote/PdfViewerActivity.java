package com.example.mwremote;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.text.TextUtils;
import android.text.InputFilter;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.File;
import java.io.IOException;

/** In-app PDF reader for files the phone opened from the computer (copied to the app's private cache). */
public final class PdfViewerActivity extends Activity {
    static final String EXTRA_FILE = "com.example.mwremote.PDF_FILE";
    static final String EXTRA_NAME = "com.example.mwremote.PDF_NAME";
    private PdfPagesView pages;

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        float d = getResources().getDisplayMetrics().density;
        File file = Files.cached(this, getIntent().getStringExtra(EXTRA_FILE));
        String name = getIntent().getStringExtra(EXTRA_NAME);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.WHITE);
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(Math.round(4 * d), Math.round(6 * d), Math.round(8 * d), Math.round(6 * d));
        Button back = new Button(this, null, android.R.attr.borderlessButtonStyle);
        back.setText("‹ 返回");
        back.setOnClickListener(v -> finish());
        TextView title = new TextView(this);
        title.setText(name == null ? "PDF" : name);
        title.setTextSize(16);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(Color.rgb(29, 36, 48));
        title.setSingleLine(true);
        title.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        Button other = new Button(this, null, android.R.attr.borderlessButtonStyle);
        other.setText("其他应用打开");
        other.setTextColor(Color.rgb(47, 98, 230));
        other.setOnClickListener(v -> { if (file != null) Files.openWith(this, file, "application/pdf"); });
        bar.addView(back, new LinearLayout.LayoutParams(-2, -2));
        bar.addView(title, new LinearLayout.LayoutParams(0, -2, 1));
        bar.addView(other, new LinearLayout.LayoutParams(-2, -2));
        root.addView(bar, new LinearLayout.LayoutParams(-1, -2));

        FrameLayout stage = new FrameLayout(this);
        pages = new PdfPagesView(this);
        stage.addView(pages, new FrameLayout.LayoutParams(-1, -1));
        TextView indicator = new TextView(this);
        indicator.setTextColor(Color.WHITE);
        indicator.setTextSize(13);
        indicator.setPadding(Math.round(12 * d), Math.round(4 * d), Math.round(12 * d), Math.round(4 * d));
        GradientDrawable pill = new GradientDrawable();
        pill.setColor(Color.argb(170, 20, 24, 32));
        pill.setCornerRadius(999);
        indicator.setBackground(pill);
        indicator.setContentDescription("点击页码跳转");
        indicator.setOnClickListener(v -> showPageJump());
        FrameLayout.LayoutParams at = new FrameLayout.LayoutParams(-2, -2, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        at.bottomMargin = Math.round(18 * d);
        stage.addView(indicator, at);
        TextView message = new TextView(this);
        message.setGravity(Gravity.CENTER);
        message.setTextSize(15);
        message.setPadding(Math.round(28 * d), 0, Math.round(28 * d), 0);
        message.setVisibility(View.GONE);
        stage.addView(message, new FrameLayout.LayoutParams(-1, -1));
        root.addView(stage, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);

        pages.setListener((current, total) -> indicator.setText(current + " / " + total));
        indicator.setVisibility(View.GONE);
        message.setVisibility(View.VISIBLE);
        message.setText("正在打开 PDF…");
        pages.open(file, (error, count) -> {
            if (isFinishing() || isDestroyed()) return;
            if (error == null) {
                message.setVisibility(View.GONE);
                indicator.setVisibility(View.VISIBLE);
                indicator.setText("1 / " + count);
                return;
            }
            pages.setVisibility(View.GONE);
            indicator.setVisibility(View.GONE);
            message.setVisibility(View.VISIBLE);
            message.setText(error instanceof SecurityException ? "这个 PDF 已加密，内置阅读器不能打开。\n可点右上角「其他应用打开」。"
                    : "内置阅读器打不开这个 PDF（文件可能已损坏）。\n可点右上角「其他应用打开」。");
        });
    }

    private void showPageJump() {
        final int count = pages.pageCount();
        if (count < 1) return;
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_NUMBER);
        input.setSingleLine(true);
        input.setFilters(new InputFilter[]{new InputFilter.LengthFilter(10)});
        input.setContentDescription("目标页码");
        input.setHint("1 – " + count);
        input.setText(String.valueOf(pages.currentPage() + 1));
        input.selectAll();
        int inset = Math.round(24 * getResources().getDisplayMetrics().density);
        FrameLayout body = new FrameLayout(this);
        body.setPadding(inset, 0, inset, 0);
        body.addView(input, new FrameLayout.LayoutParams(-1, -2));
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("跳转到页码")
                .setView(body).setNegativeButton("取消", null).setPositiveButton("跳转", null).create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            int page = 0;
            try { page = Integer.parseInt(input.getText().toString().trim()); }
            catch (NumberFormatException invalid) { /* Show the same range hint below. */ }
            if (page < 1 || page > count || !pages.goToPage(page - 1)) {
                input.setError("请输入 1 – " + count + " 之间的页码");
                return;
            }
            dialog.dismiss();
        }));
        dialog.show();
    }

    @Override protected void onDestroy() {
        if (pages != null) pages.close();
        super.onDestroy();
    }
}
