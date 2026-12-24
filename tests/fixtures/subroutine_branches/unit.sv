// Subroutines at $unit scope and in packages of this file (#575).
`ifdef FPGA
task automatic unit_same(output logic o, input logic i);
  o = i;
endtask
task automatic unit_other(input logic i, output logic o);
  o = i;
endtask
`else
task automatic unit_same(output logic o, input logic i);
  o = i;
endtask
task automatic unit_other(output logic o, input logic i);
  o = i;
endtask
`endif

package near_pkg;
`ifdef FPGA
  task automatic near_load(input logic i, output logic o);
    o = i;
  endtask
`else
  task automatic near_load(output logic o, input logic i);
    o = i;
  endtask
`endif
endpackage

module of_unit(input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) unit_same(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module of_unit_other(input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) unit_other(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module of_near_package(input logic ca, cb, d, output logic q);
  import near_pkg::*;
  logic m;
  always_ff @(posedge ca) near_load(m, d);
  always_ff @(posedge cb) q <= m;
endmodule

module of_near_scope(input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) near_pkg::near_load(m, d);
  always_ff @(posedge cb) q <= m;
endmodule
