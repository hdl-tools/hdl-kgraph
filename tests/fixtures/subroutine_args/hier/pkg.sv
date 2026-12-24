// #510: package tasks with an argument of a skipped branch, for tops.sv.
package tasks_pkg;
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
