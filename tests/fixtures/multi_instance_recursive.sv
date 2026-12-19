// #180 fixture: a collapse the per-instance expansion cannot resolve. A
// recursively instantiated module (the classic parameterised tree) swaps its
// clocks at every level, so its instance paths never bottom out syntactically
// (the generate condition is not evaluated). The expansion stops at
// MAX_CONTEXT_DEPTH and the report must stay `cdc_analysis: "degraded"`.
module rec_swap #(
    parameter int N = 2
) (
    input  logic lclk,
    input  logic rclk,
    input  logic d,
    output logic q
);
  logic r;
  always_ff @(posedge lclk) r <= d;
  if (N > 0) begin : g_sub
    rec_swap #(.N(N - 1)) u_sub (
        .lclk(rclk),
        .rclk(lclk),
        .d    (r),
        .q    (q)
    );
  end
endmodule

module rec_top (
    input  logic x_clk,
    input  logic y_clk,
    input  logic d,
    output logic q
);
  rec_swap #(.N(2)) u_root (
      .lclk(x_clk),
      .rclk(y_clk),
      .d    (d),
      .q    (q)
  );
endmodule
