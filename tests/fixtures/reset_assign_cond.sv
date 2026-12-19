// #201: reset copies that exist only in some elaborations are not followed.
// The core reset is picked in an if-generate (a plain copy of the POR reset
// in one branch, of the soft reset in the other), and a passthrough module is
// only instantiated inside a generate branch. Generate conditions are not
// elaborated, so neither copy merges two resets.
module rac_pass (input logic i, output logic o);
  assign o = i;
endmodule

module rac_regs (
    input  logic clk_i,
    input  logic rst_ni,
    input  logic d_i,
    output logic q_o
);
  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) q_o <= 1'b0;
    else         q_o <= d_i;
  end
endmodule

module rac_top #(parameter bit USE_POR = 1'b1) (
    input  logic clk_i,
    input  logic por_rst_n,
    input  logic soft_rst_n,
    input  logic dbg_rst_n,
    input  logic d_i,
    output logic q_o
);
  logic core_rst_n, dbg_core_rst_n, a, b, c, e;
  if (USE_POR) begin : g_por
    assign core_rst_n = por_rst_n;
  end else begin : g_soft
    assign core_rst_n = soft_rst_n;
  end
  if (USE_POR) begin : g_dbg
    rac_pass u_pass (.i(dbg_rst_n), .o(dbg_core_rst_n));
  end
  rac_regs u_por  (.clk_i(clk_i), .rst_ni(por_rst_n),      .d_i(d_i), .q_o(a));
  rac_regs u_soft (.clk_i(clk_i), .rst_ni(soft_rst_n),     .d_i(a),   .q_o(b));
  rac_regs u_dbg  (.clk_i(clk_i), .rst_ni(dbg_rst_n),      .d_i(b),   .q_o(q_o));
  rac_regs u_core (.clk_i(clk_i), .rst_ni(core_rst_n),     .d_i(b),   .q_o(c));
  rac_regs u_dcor (.clk_i(clk_i), .rst_ni(dbg_core_rst_n), .d_i(c),   .q_o(e));
endmodule
