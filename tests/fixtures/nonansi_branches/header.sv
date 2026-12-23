// #444: non-ANSI port lists whose branches name the same port. No macro is
// defined; `leaf` holds an unsynchronized ca -> cb crossing.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule

// The skipped copy of `d` first.
module skipped_first(ca, cb,
`ifdef SYNTHESIS
  d,
`else
  d, dbg,
`endif
  q);
  input logic ca, cb, d;
`ifndef SYNTHESIS
  input logic dbg;
`endif
  output q;
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

// The `ifndef twin: the selected copy first, and a port of the skipped branch.
module selected_first(ca, cb,
`ifndef SYNTHESIS
  d,
`else
  d, scan,
`endif
  q);
  input logic ca, cb, d;
`ifdef SYNTHESIS
  input logic scan;
`endif
  output q;
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

// The branches list the ports in another order.
module reordered(
`ifdef SYNTHESIS
  a, b, c,
`else
  c, b, a,
`endif
  q);
  input a, b, c;
  output q;
endmodule

// A chain: `d` in every branch, one port of its own in each.
module chain(ca,
`ifdef FPGA
  d, fpga,
`elsif ASIC
  asic, d,
`else
  d, dbg,
`endif
  q);
  input ca;
`ifdef FPGA
  inout [1:0] d;
  input fpga;
`elsif ASIC
  output [3:0] d;
  input asic;
`else
  input [7:0] d;
  input dbg;
`endif
  output q;
endmodule

// The same in the middle of a line.
module midline(ca, `ifdef SYNTHESIS d, q, `else q, d, `endif en);
  input ca, d, en;
  output q;
endmodule

// The redeclaration of a repeated port is one PORT with it (#450).
module redeclared(ca,
`ifdef SYNTHESIS
  q,
`else
  q, dbg,
`endif
  d);
  input ca, d;
`ifndef SYNTHESIS
  input dbg;
`endif
  output [7:0] q;
  reg [7:0] q;
endmodule

// No copy is selected: the first stays, with the last direction.
module unselected(
`ifdef FPGA
  d,
`elsif ASIC
  d,
`endif
  q);
`ifdef FPGA
  input d;
`elsif ASIC
  inout d;
`endif
  output q;
endmodule

// A real duplicate: the first stays, with the last direction.
module duplicate(d, d, q);
  input d;
  inout d;
  output q;
endmodule
