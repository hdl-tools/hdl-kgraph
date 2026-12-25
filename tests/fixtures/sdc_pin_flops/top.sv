// #430: pins of instances whose flops are behind a copy, are several, are in a
// generate block, or take the pin as their clock.
module fclk(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule

module fasg(input logic cb, d, output logic q, output logic qn);  // -to u/q, u/qn
  logic q_int, q_mid;
  always_ff @(posedge cb) q_int <= d;
  assign q_mid = q_int;
  assign q = q_mid;
  assign qn = ~q_int;
endmodule

module fasgin(input logic ca, d, output logic q);  // -from u/d
  logic d_int;
  assign d_int = d;
  always_ff @(posedge ca) q <= d_int;
endmodule

module ftwo(input logic ca, cb, d, e, output logic x, y, z);
  logic a_q, b_q, c_q;
  always_ff @(posedge ca) begin
    a_q <= d;
    c_q <= e;
  end
  if (1) begin : gg
    logic g_q;
    always_ff @(posedge ca) g_q <= ~d;
    always_ff @(posedge cb) y <= g_q;
  end
  always_ff @(posedge cb) x <= a_q;
  always_ff @(posedge cb) z <= c_q;
endmodule

module top(input logic ca, cb, d0, e0, output logic [6:0] q);
  logic x_q, l_q;
  always_ff @(posedge ca) x_q <= d0;
  always_ff @(posedge cb) q[3] <= l_q;
  fclk u_clk (.ca(ca), .cb(cb), .d(d0), .q(q[0]));
  fasg u_asg (.cb(cb), .d(x_q), .q(q[1]), .qn(q[2]));
  fasgin u_in (.ca(ca), .d(d0), .q(l_q));
  ftwo u_two (.ca(ca), .cb(cb), .d(d0), .e(e0), .x(q[4]), .y(q[5]), .z(q[6]));
endmodule
