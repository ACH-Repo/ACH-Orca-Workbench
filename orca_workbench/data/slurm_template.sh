#!/bin/bash -l
#SBATCH --partition=long
#SBATCH --nodes=1 --ntasks-per-node=!!##CORES##!! --cpus-per-task=1 --exclusive
#SBATCH --mem=60G
#SBATCH --job-name=!!##JOBID##!!
#SBATCH --output=!!##RUNDIR##!!/%x-%j.out
#SBATCH --error=!!##RUNDIR##!!/%x-%j.err
#SBATCH --mail-type=ALL
#SBATCH --mail-user=!!##USERMAIL##!!
#SBATCH --signal=B:SIGQUIT@120


ORIGIN=$PWD
echo "The current dir ${PWD}"

echo "Entering !!##RUNDIR##!!"
cd !!##RUNDIR##!!

INPUT_FILE=!!##INPFILE##!!
echo "The inp file is ${INPUT_FILE}"

WORK_DIRECTORY_TO_STORE_RESULTS=$PWD
echo "The wdir is ${WORK_DIRECTORY_TO_STORE_RESULTS}"

# Optional workflow gate: a Condition node injects a check here that exits 0
# (skipping this calculation) before any modules are loaded or work is done, if
# the condition on the feeding job's output isn't met. Empty for normal jobs.
!!##PREAMBLE##!!

module purge
module load orca/6.0.1-shared

LOCAL_COMPUTE_DIRECTORY=/scratch/${SLURM_JOB_ID}
echo "The compute dir is ${LOCAL_COMPUTE_DIRECTORY}. Entering."
mkdir -p ${LOCAL_COMPUTE_DIRECTORY}

# Copy aux files back from node-local /scratch to the shared filesystem.
# Triggered on normal exit or any of the signals trapped below — including
# the SIGQUIT SLURM sends 120s before walltime expires (see --signal above).
finalize_job()
{
  echo  "function finalize_job called at `date`"
  # ORCA's scratch files (name.tmp, name.SCFVE.tmp.0, name.cpscfvec.LINEQ_B.tmp.0,
  # name.cpscfvec.POPLE_S.tmp.proc3.0, ...) are of no use once ORCA has stopped and
  # a failed frequency job leaves gigabytes of them: they stay on the node.
  rm --force ${LOCAL_COMPUTE_DIRECTORY}/*.tmp ${LOCAL_COMPUTE_DIRECTORY}/*.tmp.*
  cp --archive --update --verbose \
      ${LOCAL_COMPUTE_DIRECTORY}/* \
      ${WORK_DIRECTORY_TO_STORE_RESULTS}
  rm --recursive --force ${LOCAL_COMPUTE_DIRECTORY}
}

echo "hitting trap."
trap -- 'finalize_job' USR1 SIGQUIT SIGINT SIGABRT SIGKILL \
                       SIGHUP SIGTERM EXIT TERM

echo "Copying ${INPUT_FILE} to ${LOCAL_COMPUTE_DIRECTORY}."
cp --archive --update --verbose \
      ${INPUT_FILE} \
      ${LOCAL_COMPUTE_DIRECTORY}


echo "entering local compute dir ${LOCAL_COMPUTE_DIRECTORY}"
cd ${LOCAL_COMPUTE_DIRECTORY}

# stdbuf -oL -eL forces line-buffered stdout/stderr so ORCA progress appears
# in the SLURM .out file on the shared FS in (near) real time. Without this,
# Linux block-buffers stdout and you only see output in large chunks.
echo "Starting orca: "
stdbuf -oL -eL $( which --skip-alias orca ) $( basename ${INPUT_FILE} ) &
wait $!
ORCA_STATUS=$?

# How ORCA really ended, for SLURM. Without this the script ends with the status
# of its last command (`cd`, always 0): SLURM then calls a crashed ORCA
# COMPLETED, and a job waiting on this one (--dependency=afterok) starts from a
# half-finished result. In case ORCA exits 0 after an error in one of its
# sub-programs, the end of its output is checked too (before the copy-back below
# appends its own lines). The output file is the --output line above.
ORCA_OUTPUT=${WORK_DIRECTORY_TO_STORE_RESULTS}/${SLURM_JOB_NAME}-${SLURM_JOB_ID}.out
if [ ${ORCA_STATUS} -eq 0 ] && [ -f "${ORCA_OUTPUT}" ] && \
   ! tail -c 100000 "${ORCA_OUTPUT}" | grep -q "ORCA TERMINATED NORMALLY"; then
  ORCA_STATUS=1
fi
echo "ORCA exit status for SLURM: ${ORCA_STATUS}"

echo "Finalizing job"
finalize_job

echo "trap call"
trap - USR1 SIGQUIT SIGINT SIGABRT SIGKILL \
       SIGHUP SIGTERM EXIT TERM

echo "return to origin."
cd ${ORIGIN}
exit ${ORCA_STATUS}
