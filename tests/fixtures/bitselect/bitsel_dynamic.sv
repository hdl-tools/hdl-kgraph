// #224: selects that are no static links.
//  * bs_dyn — the bit is picked by a run-time index (`x[sel_q]`): which bit
//    the synchronizer drives is not known statically, but it is one of x, so
//    the clk_c reader of x sees a crossing with logic in front (#520).
//  * bs_clk_bus — two leaves clocked by different bits of one clock bus: the
//    bus must not merge their clocks into one domain, so the clk_bus[0] ->
//    clk_bus[1] crossing between them stays visible.

module bs_dyn_sync (input logic clk_i, input logic d_i, output logic q_o);
  logic meta_q;
  always_ff @(posedge clk_i) begin
    meta_q <= d_i;
    q_o <= meta_q;
  end
endmodule

module bs_dyn (
  input logic clk_a, input logic clk_b, input logic clk_c,
  input logic [1:0] sel_i, input logic d_i, output logic [3:0] x_c);
  logic [1:0] sel_q;
  logic [3:0] x;
  logic d_q;
  always_ff @(posedge clk_a) d_q <= d_i;
  always_ff @(posedge clk_b) sel_q <= sel_i;
  bs_dyn_sync u_sync (.clk_i(clk_b), .d_i(d_q), .q_o(x[sel_q]));
  always_ff @(posedge clk_c) x_c <= x;
endmodule

module bs_leaf_tx (input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module bs_leaf_rx (input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module bs_clk_bus (input logic [1:0] clk_bus, input logic d, output logic q);
  logic mid;
  bs_leaf_tx u_tx (.clk(clk_bus[0]), .d(d), .q(mid));
  bs_leaf_rx u_rx (.clk(clk_bus[1]), .d(mid), .q(q));
endmodule
