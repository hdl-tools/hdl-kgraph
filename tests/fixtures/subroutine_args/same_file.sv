// #510: a package and $unit tasks of the same file, and synchronizers written as
// a task with an argument of a skipped branch.
package local_pkg;
  task automatic written (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask

  task automatic inherits (
      input logic x,
      output logic y1,
`ifdef DBG
      input logic dbg,
`endif
      q1
  );
    y1 = x;
    q1 = x;
  endtask

  task automatic plain (
      input logic x,
      output logic y1,
      output logic q1
  );
    y1 = x;
    q1 = x;
  endtask

  task automatic sync2 (
      input logic i,
`ifdef DBG
      input logic dbg,
`endif
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
  endtask
endpackage

task automatic unit_task (
    input logic x,
    output logic y1,
`ifdef DBG
    input logic dbg,
`endif
    output logic q1
);
  y1 = x;
  q1 = x;
endtask

module pkg_written (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import local_pkg::*;
  always_ff @(posedge clk_a) written(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_inherits (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import local_pkg::*;
  always_ff @(posedge clk_a) local_pkg::inherits(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_inherits_named (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import local_pkg::*;
  always_ff @(posedge clk_a) inherits(.x(d), .y1(y), .q1(a_q));
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_plain (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import local_pkg::*;
  always_ff @(posedge clk_a) plain(
`ifdef DBG
      1'b0,
`else
      d,
`endif
      y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module unit_scope (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  always_ff @(posedge clk_a) unit_task(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module sync_plain (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  task automatic sync2 (
      input logic i,
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
  endtask
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q, s1, q);
endmodule

module sync_ordered (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  task automatic sync2 (
      input logic i,
`ifdef DBG
      input logic dbg,
`endif
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
  endtask
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q, s1, q);
endmodule

module sync_named (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  task automatic sync2 (
      input logic i,
`ifdef DBG
      input logic dbg,
`endif
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
  endtask
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(.i(a_q), .m(s1), .o(q));
endmodule

module sync_given (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  task automatic sync2 (
      input logic i,
`ifdef DBG
      input logic dbg,
`endif
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
  endtask
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q,
`ifdef DBG
      1'b1,
`endif
      s1, q);
endmodule

module sync_uses (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1, dbg;
  task automatic sync2 (
      input logic i,
`ifdef DBG
      input logic dbg,
`endif
      inout logic m,
      output logic o
  );
    o = m;
    m = i;
`ifdef DBG
    if (dbg) o = 1'b0;
`endif
  endtask
  assign dbg = d;  // not the task's dbg
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q, s1, q);
endmodule

module sync_import (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  import local_pkg::*;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q, s1, q);
endmodule
