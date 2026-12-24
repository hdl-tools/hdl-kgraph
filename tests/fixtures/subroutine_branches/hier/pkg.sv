// Package tasks per `ifdef branch, for the callers in tops.sv (#575).
package far_pkg;
`ifdef FPGA
  task automatic load(input logic i, output logic o);
    o = i;
  endtask
  task automatic invert(output logic o, input logic i);
    o = i;
  endtask
  task automatic sync2(input logic a, inout logic s1, output logic s2);
    s2 = s1;
    s1 = a;
  endtask
`else
  task automatic load(output logic o, input logic i);
    o = i;
  endtask
  task automatic invert(output logic o, input logic i);
    o = ~i;
  endtask
  task automatic sync2(input logic a, inout logic s1, output logic s2);
    begin
      s2 = s1;
      s1 = a;
    end
  endtask
`endif
endpackage

package fpga_pkg;
  task automatic put(input logic i, output logic o);
    o = i;
  endtask
endpackage

package asic_pkg;
  task automatic put(output logic o, input logic i);
    o = i;
  endtask
endpackage
