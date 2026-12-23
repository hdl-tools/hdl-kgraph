// #444: body declarations per branch of ports the header lists once. No macro
// is defined.
module direction_first(ca, d, q);
  input ca;
`ifndef BIDIR
  input logic d;
`else
  inout wire d;
`endif
  output q;
endmodule

module direction_last(ca, d, q);
  input ca;
`ifdef BIDIR
  inout wire d;
`else
  input logic d;
`endif
  output q;
endmodule

module direction_chain(d, q);
`ifdef FPGA
  inout [1:0] d;
`elsif ASIC
  output [3:0] d;
`else
  input [7:0] d;
`endif
`ifndef FPGA
  output q;
`elsif ASIC
  input q;
`else
  inout q;
`endif
endmodule

// Width, signedness, net or variable, dimensions and attributes.
module typed(a, b, c, d);
`ifndef FPGA
  output reg signed [7:0] a;
`else
  inout tri [3:0] a;
`endif
`ifndef FPGA
  output b;
  (* ASYNC_REG = "TRUE" *) reg [1:0] b;
`else
  input b;
  (* KEEP = "TRUE" *) wire [3:0] b;
`endif
`ifndef FPGA
  output c;
  wire c;
`else
  input unsigned [3:0] c;
`endif
`ifndef FPGA
  output logic d [1:0];
`else
  inout wire [1:0] d;
`endif
endmodule

// One declaration in a branch, two in the other, either way round.
module split(q, r, s, t);
`ifdef FPGA
  output q; reg q;
`else
  output reg q;
`endif
`ifdef FPGA
  inout wire [3:0] r;
`else
  output r; reg r;
`endif
`ifndef FPGA
  output s; reg s;
`else
  inout wire [3:0] s;
`endif
`ifndef FPGA
  output reg t;
`else
  input [3:0] t; wire [3:0] t;
`endif
endmodule

// A skipped name inside a list of a plain declaration.
module in_list(a, b, d);
`ifndef FPGA
  inout [1:0] d;
`endif
  input a,
`ifdef FPGA
  d,
`endif
  b;
endmodule

// A body port the header does not list as a name.
module unlisted(q);
`ifdef FPGA
  inout [3:0] e;
`else
  input e;
`endif
  output q;
endmodule

// Skipped declarations only: the last direction, as before.
module undeclared(d, q);
`ifdef FPGA
  input d;
`endif
`ifdef ASIC
  inout d;
`endif
  output q;
endmodule
