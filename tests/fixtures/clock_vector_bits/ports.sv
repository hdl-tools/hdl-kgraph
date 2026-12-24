// #661: bits of a clock vector on ports, through generate loops, instance arrays,
// part selects, concatenations and modules that are used on several clocks.
module ff(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module two(input logic [1:0] k, input logic d, output logic q);
  logic m;
  always_ff @(posedge k[0]) m <= d;
  always_ff @(posedge k[1]) q <= m;
endmodule

module inst_bits(input logic [1:0] ck, input logic d, output logic b);
  logic a;
  ff u0 (.c(ck[0]), .d(d), .q(a));
  ff u1 (.c(ck[1]), .d(a), .q(b));
endmodule

module inst_slice(input logic [3:0] ck, input logic d, output logic b);
  two u (.k(ck[2:1]), .d(d), .q(b));
endmodule

module inst_mixed(input logic ca, cb, d, output logic y, z);
  two u_same (.k({ca, ca}), .d(d), .q(y));
  two u_two (.k({cb, ca}), .d(d), .q(z));
endmodule

module gen_clocks(input logic ca, cb, output logic [1:0] o);
  assign o = {cb, ca};
endmodule

module from_output(input logic ca, cb, d, output logic b);
  logic [1:0] ck;
  logic a;
  gen_clocks u_gen (.ca(ca), .cb(cb), .o(ck));
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module loop_process #(parameter N = 2)(input logic [N-1:0] ck, input logic d, output logic b);
  logic [N-1:0] s;
  for (genvar i = 0; i < N; i++) begin : g
    always_ff @(posedge ck[i]) s[i] <= d;
  end
  always_ff @(posedge ck[0]) b <= ^s;
endmodule

module loop_inst #(parameter N = 2)(input logic [N-1:0] ck, input logic d, output logic b);
  logic [N-1:0] s;
  for (genvar i = 0; i < N; i++) begin : g
    ff u (.c(ck[i]), .d(d), .q(s[i]));
  end
  always_ff @(posedge ck[0]) b <= s[1];
endmodule

module loop_local(input logic [1:0] ck, input logic d, output logic b);
  logic [1:0] s;
  for (genvar i = 0; i < 2; i++) begin : g
    logic lck;
    assign lck = ck[i];
    always_ff @(posedge lck) s[i] <= d;
  end
  always_ff @(posedge ck[0]) b <= s[1];
endmodule

module inst_array(input logic [1:0] ck, input logic d, output logic b);
  logic [1:0] s;
  ff u [1:0] (.c(ck), .d(d), .q(s));
  always_ff @(posedge ck[0]) b <= s[1];
endmodule
