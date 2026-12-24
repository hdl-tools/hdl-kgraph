// #576: tasks and functions that callers in other files call. A call drives the
// output arguments also when the body cannot be inlined.
package pk;
  logic pv;

  task automatic note(input logic x);
  endtask

  task automatic skipped_return(output logic o, input logic i);
    o = i;
`ifdef DBG
    return;
`endif
  endtask

  task automatic skipped_call(output logic o, input logic i);
    o = i;
`ifdef DBG
    note(i);
`endif
  endtask

  task automatic skipped_delay(output logic o, input logic i);
    o = i;
`ifdef DBG
    #1;
`endif
  endtask

  task automatic skipped_nonblocking(output logic o, input logic i);
    o = i;
`ifdef DBG
    o <= i;
`endif
  endtask

  task automatic skipped_read_back(output logic o, input logic i);
    o = i;
`ifdef DBG
    if (o) o = i;
`endif
  endtask

  task automatic skipped_variable(output logic o, input logic i);
    o = i;
`ifdef DBG
    o = pv;
`endif
  endtask

  task automatic plain(output logic o, input logic i);
    o = i;
  endtask

  task automatic returns(output logic o, input logic i);
    o = i;
    return;
  endtask

  function automatic void put(output logic o, input logic i);
    o = i;
  endfunction

  function automatic logic also(output logic o, input logic i);
    o = i;
    return i;
  endfunction

  // Synchronizers, with code that a compile without DBG does not have.
  task automatic sync_display(input logic i, ref logic s1, ref logic s2);
    s2 = s1;
    s1 = i;
`ifdef DBG
    $display("%b", i);
`endif
  endtask

  task automatic sync_return(input logic i, ref logic s1, ref logic s2);
`ifdef DBG
    if (i) return;
`endif
    s2 = s1;
    s1 = i;
  endtask

  // The code of DBG may put logic between the stages.
  task automatic sync_override(input logic i, input logic en, ref logic s1, ref logic s2);
    s2 = s1;
    s1 = i;
`ifdef DBG
    s2 <= s1 & en;
`endif
  endtask
endpackage

package pj;
  task automatic plain(output logic o, input logic i);
    o = ~i;
  endtask
endpackage
