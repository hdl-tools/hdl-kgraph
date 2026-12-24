// #548: `by_*` launches a register, one bit of which crosses through two flops.
// Another module takes a second bit by a hierarchical name, for which the graph
// has no edge, so the crossing stays multi-bit.
module by_reference(input logic clk, input logic [7:0] d, output logic o);
  logic [7:0] a_q;
  always_ff @(posedge clk) a_q <= d;
  assign o = a_q[1];
endmodule

module by_copy(input logic clk, input logic [7:0] d, output logic o);
  logic [7:0] b_q;
  logic copy;
  always_ff @(posedge clk) b_q <= d;
  assign o = b_q[1];
  assign copy = b_q[2];
endmodule

module by_external_name(input logic clk, input logic [7:0] d, output logic o);
  logic [7:0] Ext_Q;
  always_ff @(posedge clk) Ext_Q <= d;
  assign o = Ext_Q[1];
endmodule

// Nothing else reads it.
module by_port(input logic clk, input logic [7:0] d, output logic o);
  logic [7:0] p_q;
  always_ff @(posedge clk) p_q <= d;
  assign o = p_q[1];
endmodule

module top(input logic ca, input logic cb, input logic [7:0] d, output logic [5:0] r);
  logic o0, o1, o2, o3, s0, s1, s2, s3;
  by_reference u_ref (.clk(ca), .d(d), .o(o0));
  by_copy u_copy (.clk(ca), .d(d), .o(o1));
  by_external_name u_ext (.clk(ca), .d(d), .o(o2));
  by_port u_port (.clk(ca), .d(d), .o(o3));
  always_ff @(posedge cb) begin s0 <= o0; r[0] <= s0; end
  always_ff @(posedge cb) begin s1 <= o1; r[1] <= s1; end
  always_ff @(posedge cb) begin s2 <= o2; r[2] <= s2; end
  always_ff @(posedge cb) begin s3 <= o3; r[3] <= s3; end
  always_ff @(posedge cb) r[4] <= u_ref.a_q[2];
  always_ff @(posedge cb) r[5] <= u_copy.copy;
endmodule
