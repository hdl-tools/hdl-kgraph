module far_import(input logic ca, cb, d, output logic q);
  import far_pkg::*;
  logic m;
  always_ff @(posedge ca) load(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module far_scope(input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) far_pkg::load(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module far_bodies(input logic ca, cb, d, output logic q);
  import far_pkg::invert;
  logic m;
  always_ff @(posedge ca) invert(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module far_sync(input logic ca, cb, d, output logic q);
  import far_pkg::*;
  logic a_q, s1;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sync2(a_q, s1, q);
endmodule

// The import is per branch, not the declaration.
module far_either(input logic ca, cb, d, output logic q);
`ifdef FPGA
  import fpga_pkg::*;
`else
  import asic_pkg::*;
`endif
  logic m;
  always_ff @(posedge ca) put(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

// The module has its own in one branch, and the package's in the other.
module far_or_own(input logic ca, cb, d, output logic q);
  import asic_pkg::*;
  logic m;
`ifdef FPGA
  task put(input logic i, output logic o);
    o = i;
  endtask
`endif
  always_ff @(posedge ca) put(m, d);
  always_ff @(posedge cb) q <= m;
endmodule
