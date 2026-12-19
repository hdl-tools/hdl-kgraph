// #216: a clock gated from a single source clock shares that source's domain.
// x_a is launched on clk_a and read on every derived clock below: only the
// readers on a clock that is NOT gated from clk_a report a crossing.
module gt_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

// An ICG by structure: a latch on the low phase of clk, then an AND.
module gt_icg(input logic clk, input logic en, input logic test_en, output logic gclk);
  logic en_latch;
  always_latch if (!clk) en_latch = en | test_en;
  assign gclk = clk & en_latch;
endmodule

// A library ICG cell without a body: ports only, so no structure to recognise.
module gz_icg_bbox(input logic CLK, input logic ENA, output logic GCLK);
endmodule

module gt_top #(parameter bit ALT = 1'b0) (
    input  logic clk_a,
    input  logic clk_b,
    input  logic en,
    input  logic en2,
    input  logic sel,
    input  logic d,
    output logic q_and, q_or, q_not, q_g2, q_icg_a, q_icg_b, q_bbox,
    output logic q_mux, q_andor, q_div, q_b, q_alt, q_ifdef
);
  logic x_a;
  gt_regs u_src(.clk(clk_a), .d(d), .q(x_a));
  // The enables are driven (an undriven input could be a second clock).
  logic en_q, en2_q;
  always_ff @(posedge clk_a) begin
    en_q <= en;
    en2_q <= en2;
  end

  // Gated: one clock and non-clock terms.
  logic g_and, g_or, g_not, g2;
  assign g_and = clk_a & en_q;
  assign g_or = clk_a | ~en_q;
  wire g_not_w = ~(~clk_a | en_q);
  assign g_not = g_not_w;
  // Gated from gated.
  assign g2 = g_and & en2_q;
  gt_regs u_and(.clk(g_and), .d(x_a), .q(q_and));
  gt_regs u_or(.clk(g_or), .d(x_a), .q(q_or));
  gt_regs u_not(.clk(g_not), .d(x_a), .q(q_not));
  gt_regs u_g2(.clk(g2), .d(x_a), .q(q_g2));

  // An ICG module instantiated on two different clocks (analysed per instance).
  logic gclk_a, gclk_b;
  gt_icg u_cg_a(.clk(clk_a), .en(en), .test_en(1'b0), .gclk(gclk_a));
  gt_icg u_cg_b(.clk(clk_b), .en(en), .test_en(1'b0), .gclk(gclk_b));
  gt_regs u_icg_a(.clk(gclk_a), .d(x_a), .q(q_icg_a));
  gt_regs u_icg_b(.clk(gclk_b), .d(x_a), .q(q_icg_b));

  // A blackbox ICG cell: not recognised, its output stays its own domain.
  logic g_bbox;
  gz_icg_bbox u_bbox(.CLK(clk_a), .ENA(en), .GCLK(g_bbox));
  gt_regs u_bb(.clk(g_bbox), .d(x_a), .q(q_bbox));

  // Not gated: a mux of two clocks, an AND-OR mux, a divider, another clock.
  logic mux, andor, div;
  assign mux = sel ? clk_a : clk_b;
  assign andor = (clk_a & sel) | (clk_b & ~sel);
  always_ff @(posedge clk_a) div <= ~div;
  gt_regs u_mux(.clk(mux), .d(x_a), .q(q_mux));
  gt_regs u_andor(.clk(andor), .d(x_a), .q(q_andor));
  gt_regs u_div(.clk(div), .d(x_a), .q(q_div));
  gt_regs u_b(.clk(clk_b), .d(x_a), .q(q_b));

  // Generate alternatives that disagree on the source: not gated.
  logic g_alt;
  if (ALT) begin : g_alt_a
    assign g_alt = clk_a & en_q;
  end else begin : g_alt_b
    assign g_alt = clk_b & en_q;
  end
  gt_regs u_alt(.clk(g_alt), .d(x_a), .q(q_alt));

  // `ifdef alternatives that agree (both-branches mode keeps both): gated.
  logic g_ifdef;
`ifdef GT_USE_CELL
  gt_icg u_cg_ifdef(.clk(clk_a), .en(en), .test_en(1'b0), .gclk(g_ifdef));
`else
  assign g_ifdef = clk_a & en_q;
`endif
  gt_regs u_ifdef(.clk(g_ifdef), .d(x_a), .q(q_ifdef));
endmodule
