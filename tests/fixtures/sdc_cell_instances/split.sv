// #329: one module, two instances on one clock. Analysed once, its input d
// stands for a_q and b_q; get_cells u_sync_a names one of them, so the module
// is expanded per instance (#279) and only a_q's crossing is waived.
module sync1(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module stop(input logic clk_a, input logic clk_b, input logic d,
            output logic qa, output logic qb);
  logic a_q, b_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_a) b_q <= !d;
  sync1 u_sync_a(.clk(clk_b), .d(a_q), .q(qa));
  sync1 u_sync_b(.clk(clk_b), .d(b_q), .q(qb));
endmodule
