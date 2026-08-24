/** Tailwind is compiled to a static file so the deployed app has no runtime
 *  dependency on a CDN. Rebuild after editing templates:
 *    npx tailwindcss -i tailwind.input.css -o app/static/tailwind.css --minify
 */
module.exports = {
  content: ["./app/templates/**/*.html"],
  safelist: [
    "bg-teal-50", "text-teal-700", "bg-slate-100", "text-slate-600",
    "bg-red-50", "text-red-700", "text-red-600", "text-amber-600",
    "text-orange-600", "u-high", "u-medium", "u-low",
  ],
  theme: { extend: {} },
  plugins: [],
};
