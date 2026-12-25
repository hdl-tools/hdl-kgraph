// The parts of design.sv whose elements are named one by one (#727).
interface bif;
  logic d;
endinterface

module leaf(input logic c, d);
  logic a_q;
  always_ff @(posedge c) a_q <= d;
endmodule

module rx(bif b, input logic c, output logic q);
  always_ff @(posedge c) q <= b.d;
endmodule
