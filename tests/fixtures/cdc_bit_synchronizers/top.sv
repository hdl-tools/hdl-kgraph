// #570: a bus through one synchronizer of one bit per bit, and what is no bus.

module loop (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  for (genvar g = 0; g < 4; g++) begin : g_bit
    sync1 u (.clk(cb), .d(q[g]), .q(r[g]));
  end
endmodule

module array (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1 u [3:0] (.clk(cb), .d(q), .q(r));
endmodule

module by_hand (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1 u0 (.clk(cb), .d(q[0]), .q(r[0]));
  sync1 u1 (.clk(cb), .d(q[1]), .q(r[1]));
endmodule

module gray (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] b, q;
  always_ff @(posedge ca) begin b <= b + 1; q <= b ^ (b >> 1); end
  for (genvar g = 0; g < 4; g++) begin : g_bit
    sync1 u (.clk(cb), .d(q[g]), .q(r[g]));
  end
endmodule

module one (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1 u0 (.clk(cb), .d(q[0]), .q(r[0]));
endmodule

module one_twice (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1 u0 (.clk(cb), .d(q[0]), .q(r[0]));
  sync1 u1 (.clk(cb), .d(q[0]), .q(r[1]));
endmodule

module two_registers (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic a, b;
  always_ff @(posedge ca) begin a <= d[0]; b <= d[1]; end
  sync1 u0 (.clk(cb), .d(a), .q(r[0]));
  sync1 u1 (.clk(cb), .d(b), .q(r[1]));
endmodule

module loop_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  for (genvar g = 0; g < 4; g++) begin : g_bit
    sync1_wrap u (.clk(cb), .d(q[g]), .q(r[g]));
  end
endmodule

module array_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1_wrap u [3:0] (.clk(cb), .d(q), .q(r));
endmodule

module by_hand_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1_wrap u0 (.clk(cb), .d(q[0]), .q(r[0]));
  sync1_wrap u1 (.clk(cb), .d(q[1]), .q(r[1]));
endmodule

module gray_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] b, q;
  always_ff @(posedge ca) begin b <= b + 1; q <= b ^ (b >> 1); end
  for (genvar g = 0; g < 4; g++) begin : g_bit
    sync1_wrap u (.clk(cb), .d(q[g]), .q(r[g]));
  end
endmodule

module one_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1_wrap u0 (.clk(cb), .d(q[0]), .q(r[0]));
endmodule

module one_twice_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] q;
  always_ff @(posedge ca) q <= d;
  sync1_wrap u0 (.clk(cb), .d(q[0]), .q(r[0]));
  sync1_wrap u1 (.clk(cb), .d(q[0]), .q(r[1]));
endmodule

module two_registers_deep (input logic ca, input logic cb, input logic [3:0] d, output logic [3:0] r);
  logic a, b;
  always_ff @(posedge ca) begin a <= d[0]; b <= d[1]; end
  sync1_wrap u0 (.clk(cb), .d(a), .q(r[0]));
  sync1_wrap u1 (.clk(cb), .d(b), .q(r[1]));
endmodule
